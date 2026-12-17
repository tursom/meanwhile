//! Optional lossless KV encoding. 0xc1 is reserved by MessagePack, so ordinary
//! records need no header. Hashes always describe the decoded content.
use super::*;
use std::borrow::Cow;
const PALETTE: &[u8] = &[0xc1, 1];
const REFERENCES: &[u8] = &[0xc1, 2];

// Pack low-cardinality pages into four-bit codes, leaving the short binary
// header and tail verbatim. Abort as soon as a seventeenth symbol is seen.
pub(super) fn pack(raw: Vec<u8>) -> Vec<u8> {
    if raw.len() < 4096 {
        return raw;
    }
    let mut codes = [u8::MAX; 256];
    let mut alphabet = [0; 16];
    let mut used = 0;
    let mut out = Vec::with_capacity(raw.len() / 2 + 256);
    out.extend(PALETTE);
    out.extend(&raw[..128]);
    for pair in raw[128..].as_chunks::<2>().0 {
        let mut code = 0;
        for byte in pair {
            let idx = &mut codes[*byte as usize];
            if *idx == u8::MAX {
                if used == 16 {
                    return raw;
                }
                alphabet[used] = *byte;
                *idx = used as u8;
                used += 1;
            }
            code = (code << 4) | *idx;
        }
        out.push(code);
    }
    out.extend(alphabet);
    out.push(*raw.last().unwrap());
    out.push((raw.len() % 2) as u8);
    out
}
pub(super) fn unpack(raw: &[u8]) -> Result<Cow<'_, [u8]>> {
    let Some(data) = raw.strip_prefix(PALETTE) else {
        return Ok(Cow::Borrowed(raw));
    };
    let (prefix, body) = data.split_first_chunk::<128>().ok_or_else(corrupt)?;
    let (pairs, tail) = body.split_last_chunk::<18>().ok_or_else(corrupt)?;
    let mut out = Vec::with_capacity(prefix.len() + 2 * pairs.len() + 1);
    out.extend(prefix);
    for &byte in pairs {
        out.push(tail[(byte >> 4) as usize]);
        out.push(tail[(byte & 15) as usize]);
    }
    match tail[17] {
        1 => out.push(tail[16]),
        0 => (),
        _ => return Err(corrupt()),
    }
    Ok(Cow::Owned(out))
}

// Receipts often echo data already persisted by the same transaction. Keep
// literal gaps and immutable CAS ranges instead of writing the same bytes twice.
type Span = (Vec<u8>, u32, u32);
#[derive(Serialize, Deserialize)]
struct Echo(Hash32, Vec<Span>, Vec<u8>);
pub(super) fn receipt(raw: Vec<u8>, blocks: &[(Hash32, Vec<u8>)]) -> Vec<u8> {
    if !(512..=1_048_576).contains(&raw.len()) {
        return raw;
    }
    const WINDOW: usize = 128;
    for (hash, block) in blocks {
        // Sample a fixed-size dictionary. A matching window is extended both
        // ways; all offsets are checked again on read.
        let mut spans = Vec::new();
        let mut start = 0;
        let mut pos = 0;
        let mut dictionary = BTreeMap::new();
        for i in (0..=block.len() - WINDOW).step_by(WINDOW) {
            dictionary.insert(&block[i..i + WINDOW], i);
        }
        while pos + WINDOW <= raw.len() && spans.len() < 64 {
            let Some(&at) = dictionary.get(&raw[pos..pos + WINDOW]) else {
                pos += 1;
                continue;
            };
            let mut lo = at;
            while pos > start && lo > 0 && raw[pos - 1] == block[lo - 1] {
                lo -= 1;
                pos -= 1;
            }
            let mut end = at + WINDOW;
            while end < block.len() && raw.get(pos + end - lo) == Some(&block[end]) {
                end += 1;
            }
            spans.push((raw[start..pos].to_vec(), lo as u32, end as u32));
            start = pos + end - lo;
            pos = start;
        }
        if !spans.is_empty() {
            if let Ok(body) = rmp_serde::to_vec(&Echo(*hash, spans, raw[start..].to_vec())) {
                if body.len() + 2 < raw.len() {
                    return [REFERENCES, &body].concat();
                }
            }
        }
    }
    raw
}
pub(super) fn read_receipt(kv: &dyn Kv, record: &[u8]) -> Result<Receipt> {
    let Some(data) = record.strip_prefix(REFERENCES) else {
        return decode(record);
    };
    let Echo(hash, spans, tail) = decode(data)?;
    let block = kv.get(&key(b'b', &hash.0))?.ok_or_else(corrupt)?;
    let mut bytes = Vec::new();
    for (literal, lo, hi) in spans {
        let range = block.get(lo as usize..hi as usize).ok_or_else(corrupt)?;
        if bytes.len() + literal.len() + range.len() > 1_048_576 {
            return Err(corrupt());
        }
        bytes.extend(literal);
        bytes.extend(range);
    }
    bytes.extend(tail);
    decode(&bytes)
}
