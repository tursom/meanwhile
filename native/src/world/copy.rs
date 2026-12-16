//! Offline WorldStore replication. Keep one source read transaction across all
//! destination commits. The caller owns the private staging path and publication.
use super::{name, Catalog, Engine, Node, CATALOG, META, NODE, RECEIPT};
use crate::{
    decode,
    storage::{Records, Scan},
    Error, Result,
};
use sha2::{Digest, Sha256};
use std::{collections::HashSet, ops::ControlFlow, path::Path};

const BATCH_BYTES: usize = 4 << 20;
const BATCH_ROWS: usize = 4096;
// WorldStore keys are at most 'R' + a 1024-byte name. Include opaque binary
// keys as well, even those beginning with 0xff (Scan's upper bound is exclusive).
const END: &[u8] = &[0xff; 1026];

fn open(path: &Path, backend: &str, create: bool) -> Result<Engine> {
    match backend {
        "sqlite" if create => Engine::sqlite(path, true),
        "sqlite" => Engine::open_slot(path, "ro"),
        #[cfg(feature = "lsm")]
        "blobdb" => Engine::lsm(path, create, crate::LsmKind::BlobDb),
        #[cfg(not(feature = "lsm"))]
        "blobdb" => Err(Error::Invalid("BlobDB requires the lsm feature")),
        _ => Err(Error::Invalid("expected sqlite or blobdb")),
    }
}

/// Copy into a *new* file or directory. On failure the caller must discard
/// its staging area. Only a successful, independently reopened copy is usable.
pub fn copy_store(
    source_path: &Path,
    target_path: &Path,
    source_backend: &str,
    target_backend: &str,
) -> Result<String> {
    // Reject aliases (including dangling symlinks) before a BlobDB open can
    // recover its WAL. The backend still performs atomic create-new below.
    match target_path.symlink_metadata() {
        Ok(_) => return Err(Error::Invalid("store target already exists")),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => (),
        Err(e) => return Err(e.into()),
    }
    if target_backend == "sqlite" && target_path.as_os_str() == ":memory:" {
        return Err(Error::Invalid("expected a database file"));
    }
    let original = inspect(
        source_path,
        source_backend,
        Some((target_path, target_backend)),
    )?;
    let copy = inspect(target_path, target_backend, None)?;
    if original != copy {
        return Err(Error::Invalid("store copy verification failed"));
    }
    Ok(copy.digest)
}

/// SHA-256 of the versioned domain and byte-sorted, length-framed record pairs.
pub fn store_digest(path: &Path, backend: &str) -> Result<String> {
    Ok(inspect(path, backend, None)?.digest)
}

#[derive(PartialEq)]
struct Verified {
    digest: String,
    nodes: serde_json::Value,
    records: u64,
}

fn inspect(path: &Path, backend: &str, target: Option<(&Path, &str)>) -> Result<Verified> {
    let mut source = open(path, backend, false)?;
    source.backend.run(false, |src| {
        let catalog: Catalog = serde_json::from_value(decode(META, &src.required(CATALOG)?)?)?;
        let nodes = catalog.check_timeline(src)?;
        let mut stream = Stream {
            src,
            catalog: &catalog,
            hash: Sha256::new().chain_update(b"meanwhile/world-store/1\0"),
            records: 0,
            links: Links::default(),
        };
        if let Some((path, kind)) = target {
            let mut dest = open(path, kind, true)?;
            let mut start = Vec::new();
            while let Some(key) = dest
                .backend
                .run(true, |dst| stream.scan(&start, Some(dst)))?
            {
                start = key;
            }
            #[cfg(feature = "lsm")]
            if kind == "blobdb" {
                dest.flush_lsm()?;
            }
        } else {
            stream.scan(b"", None)?;
        }
        Ok(Verified {
            digest: hex::encode(stream.hash.finalize()),
            nodes,
            records: stream.records,
        })
    })
}

struct Stream<'a> {
    src: &'a dyn Records,
    catalog: &'a Catalog,
    hash: Sha256,
    records: u64,
    links: Links,
}

impl Stream<'_> {
    fn scan(&mut self, start: &[u8], mut dst: Option<&mut dyn Records>) -> Result<Option<Vec<u8>>> {
        let range = Scan {
            start,
            end: END,
            reverse: false,
        };
        let mut next = None;
        let mut bytes = 0;
        let mut rows = 0;
        self.src.scan(range, &mut |key, value| {
            if let Some(tx) = dst.as_deref_mut() {
                // Let an oversized record through alone. Resume at the first
                // unconsumed key, including when one key prefixes another.
                let size = key.len() + value.len();
                if rows != 0 && (rows == BATCH_ROWS || bytes + size > BATCH_BYTES) {
                    next = Some(key.to_vec());
                    return Ok(ControlFlow::Break(()));
                }
                tx.put(key, value)?;
                rows += 1;
                bytes += size;
            }
            self.links.check(self.src, self.catalog, key, value)?;
            for field in [key, value] {
                self.hash.update((field.len() as u64).to_be_bytes());
                self.hash.update(field);
            }
            self.records += 1;
            Ok(ControlFlow::Continue(()))
        })?;
        Ok(next)
    }
}

// Validate every content address once in the scan. Check edges with point
// lookups instead of reconstructing potentially enormous historical snapshots.
#[derive(Default)]
struct Links(HashSet<[u8; 33]>);

impl Links {
    fn require(&mut self, src: &dyn Records, cid: &str) -> Result<()> {
        let mut key = [b'B'; 33];
        hex::decode_to_slice(cid, &mut key[1..])
            .map_err(|_| Error::Invalid("bad block reference"))?;
        if self.0.len() >= 8192 {
            self.0.clear();
        }
        if self.0.insert(key) {
            src.required(&key)?;
        }
        Ok(())
    }

    fn check(
        &mut self,
        src: &dyn Records,
        catalog: &Catalog,
        key: &[u8],
        value: &[u8],
    ) -> Result<()> {
        match key {
            [b'B', cid @ ..] => {
                let (kind, block) = meanwhile_codec::decode_at(cid, value).map_err(Error::Codec)?;
                match kind {
                    1 => (), // leaf
                    2 | 3 => {
                        // directory or hash shards
                        let entries = block
                            .as_object()
                            .ok_or(Error::Invalid("invalid directory"))?;
                        for link in entries.values() {
                            self.require(
                                src,
                                link.as_str().ok_or(Error::Invalid("invalid block link"))?,
                            )?;
                        }
                    }
                    _ => return Err(Error::Invalid("unknown block type")),
                }
            }
            [b'N', ..] => {
                let node: Node = serde_json::from_value(decode(NODE, value)?)?;
                for cid in [&node.state, &node.private, &node.summary] {
                    self.require(src, cid)?;
                }
            }
            [b'R', id @ ..] => {
                name(std::str::from_utf8(id).map_err(|_| Error::Invalid("invalid receipt id"))?)?;
                let row = decode(RECEIPT, value)?;
                if !row["digest"].is_string() || !row["result"].is_object() {
                    return Err(Error::Invalid("invalid receipt"));
                }
                if let Some(node) = row["result"].get("node") {
                    catalog.node(
                        src,
                        node.as_u64()
                            .ok_or(Error::Invalid("invalid receipt node"))?,
                    )?;
                }
                if !row["rendered"].is_null() {
                    self.require(
                        src,
                        row["rendered"]
                            .as_str()
                            .ok_or(Error::Invalid("invalid receipt link"))?,
                    )?;
                }
            }
            _ => (), // Catalog checked above. Preserve opaque records verbatim.
        }
        Ok(())
    }
}
