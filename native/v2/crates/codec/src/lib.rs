//! MWBL v1 blocks for the integer-only v2 data model. All integers are little endian.
//! Exact decimals and rationals travel as structured data. The legacy floating
//! point tag is reserved and rejected on both input and output.
//!
//! Offset 0: `MWBL`, format, kind, value codec, compression (one byte each).
//! Offset 8: schema, dictionary, raw length, stored length (four u32s).
//! Schema and dictionary zero mean self-describing values and no external dictionary.
//! Offset 24: SHA-256 of the domain, bytes 0..7 and 8..20, and canonical raw data.
//! Offset 56: CRC32 of bytes 0..56 and the stored data starting at offset 60.
//! The digest is independent of compression. Neither check authenticates the writer.

#![forbid(unsafe_code)]

mod value;

#[cfg(test)]
mod tests;

use miniz_oxide::deflate::compress_to_vec_zlib;
use miniz_oxide::inflate::core::{decompress, inflate_flags, DecompressorOxide};
use miniz_oxide::inflate::TINFLStatus;
use serde_json::Value;
use sha2::{Digest, Sha256};

const MAGIC: &[u8; 4] = b"MWBL";
const FORMAT: u8 = 1;
const VALUE_CODEC: u8 = 1;
const RAW: u8 = 0;
const ZLIB: u8 = 1;
const HEADER: usize = 60;
const MAX_BYTES: usize = 16 * 1024 * 1024;
const COMPRESS_AT: usize = 512;

/// Address of a newly encoded block. For stored objects always call `decode_at`.
pub fn address(blob: &[u8]) -> Result<[u8; 32], String> {
    let (header, _) = blob
        .split_first_chunk::<HEADER>()
        .ok_or("truncated block header")?;
    Ok(header[24..56].try_into().unwrap())
}

pub fn decode_at(expected: &[u8], blob: &[u8]) -> Result<(u8, Value), String> {
    if address(blob)? != expected {
        return Err("unexpected block address".into());
    }
    let kind = blob[5];
    Ok((kind, decode(kind, blob)?))
}

fn digest(header: &[u8], raw: &[u8]) -> [u8; 32] {
    Sha256::new()
        .chain_update(b"meanwhile/save-block\0")
        .chain_update(&header[..7])
        .chain_update(&header[8..20])
        .chain_update(raw)
        .finalize()
        .into()
}

fn checksum(header: &[u8], stored: &[u8]) -> [u8; 4] {
    let mut crc = crc32fast::Hasher::new();
    crc.update(&header[..56]);
    crc.update(stored);
    crc.finalize().to_le_bytes()
}

/// Encode one value (at most 16 MiB of binary data, 128 nested containers and
/// 262144 values, counting the root). `kind` is assigned by the storage layer.
pub fn encode(kind: u8, value: &Value) -> Result<Vec<u8>, String> {
    let raw = value::encode(value)?;
    let compressed = (raw.len() >= COMPRESS_AT).then(|| compress_to_vec_zlib(&raw, 6));
    let (method, stored) = match compressed {
        Some(ref data) if data.len() < raw.len() => (ZLIB, data),
        _ => (RAW, &raw),
    };

    let mut blob = Vec::with_capacity(HEADER + stored.len());
    blob.extend_from_slice(MAGIC);
    blob.extend_from_slice(&[FORMAT, kind, VALUE_CODEC, method]);
    blob.extend_from_slice(&[0; 8]);
    blob.extend_from_slice(&(raw.len() as u32).to_le_bytes());
    blob.extend_from_slice(&(stored.len() as u32).to_le_bytes());
    blob.extend_from_slice(&digest(&blob, &raw));
    blob.extend_from_slice(&checksum(&blob, stored));
    blob.extend_from_slice(stored);
    Ok(blob)
}

/// Validate and decode exactly one block of the requested kind.
pub fn decode(kind: u8, blob: &[u8]) -> Result<Value, String> {
    let (header, stored) = blob
        .split_first_chunk::<HEADER>()
        .ok_or("truncated block header")?;
    if &header[..4] != MAGIC || header[4] != FORMAT || header[6] != VALUE_CODEC {
        return Err("unsupported block format or value codec".into());
    }
    if header[5] != kind {
        return Err("block kind mismatch".into());
    }
    if header[8..16] != [0; 8] {
        return Err("unsupported schema or dictionary".into());
    }
    let raw_len = u32::from_le_bytes(header[16..20].try_into().unwrap()) as usize;
    let stored_len = u32::from_le_bytes(header[20..24].try_into().unwrap()) as usize;
    if !(1..=MAX_BYTES).contains(&raw_len) || stored_len != stored.len() || stored_len > raw_len {
        return Err("invalid block lengths".into());
    }
    if header[56..] != checksum(header, stored) {
        return Err("block checksum mismatch".into());
    }

    let inflated;
    let raw = match header[7] {
        RAW if stored_len == raw_len => stored,
        ZLIB if stored_len < raw_len => {
            inflated = inflate(stored, raw_len)?;
            &inflated
        }
        _ => return Err("invalid compression method or length".into()),
    };
    if header[24..56] != digest(header, raw) {
        return Err("block digest mismatch".into());
    }
    value::decode(raw)
}

fn inflate(stored: &[u8], raw_len: usize) -> Result<Vec<u8>, String> {
    // Even a 258-byte DEFLATE match needs at least one length and one distance bit.
    // Reject impossible claims before allocating, without multiplying untrusted lengths.
    if stored.len() < raw_len.div_ceil(4 * 258) {
        return Err("impossible zlib expansion".into());
    }
    // One fixed output buffer. No retries, concatenated streams or unused input.
    let mut raw = vec![0; raw_len];
    let flags = inflate_flags::TINFL_FLAG_PARSE_ZLIB_HEADER
        | inflate_flags::TINFL_FLAG_USING_NON_WRAPPING_OUTPUT_BUF;
    let result = decompress(
        &mut DecompressorOxide::default(),
        stored,
        &mut raw,
        0,
        flags,
    );
    if result != (TINFLStatus::Done, stored.len(), raw_len) {
        return Err("invalid zlib stream or decompressed length".into());
    }
    Ok(raw)
}
