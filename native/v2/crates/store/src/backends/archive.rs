//! Stream a consistent, length-framed KV snapshot through the system zstd
//! executable. Publish by no-clobber link only after fsync and successful exit.
use super::*;
use sha2::{Digest, Sha256};
use std::fs::{self, File};
use std::io::{BufReader, BufWriter, Read, Seek, Write};
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicU64, Ordering};

const MAGIC: &[u8] = b"meanwhile.store/2\0";
fn io(err: std::io::Error) -> KernelError {
    KernelError::new(ErrorCode::InternalError, err.to_string())
}
fn exists() -> KernelError {
    error(ErrorCode::VersionConflict, "destination exists")
}
struct Temp(std::path::PathBuf);
impl Drop for Temp {
    fn drop(&mut self) {
        let _ = fs::remove_file(&self.0);
    }
}
fn frame(out: &mut impl Write, hash: &mut Sha256, bytes: &[u8]) -> Result<()> {
    let len = u32::try_from(bytes.len())
        .map_err(|_| error(ErrorCode::BudgetExceeded, "archive record too large"))?
        .to_be_bytes();
    hash.update(len);
    hash.update(bytes);
    out.write_all(&len)
        .and_then(|_| out.write_all(bytes))
        .map_err(io)
}
fn read(input: &mut impl Read, hash: &mut Sha256) -> Result<Vec<u8>> {
    let mut len = [0; 4];
    input.read_exact(&mut len).map_err(|_| corrupt())?;
    let mut buf = Vec::new();
    let n = u32::from_be_bytes(len) as u64;
    if input.take(n).read_to_end(&mut buf).map_err(io)? as u64 != n {
        return Err(corrupt());
    }
    hash.update(len);
    hash.update(&buf);
    Ok(buf)
}
fn result(k: &str, v: &str) -> Value {
    Value::Map([(k.into(), Value::Str(v.into()))].into())
}

pub(super) fn archive(store: &PersistentBackend, path: &str) -> Result<Value> {
    static SEQ: AtomicU64 = AtomicU64::new(0);
    let target = Path::new(path);
    if target.try_exists().map_err(io)? {
        return Err(exists());
    }
    let tmp = target.with_file_name(format!(
        ".archive-{}-{}",
        std::process::id(),
        SEQ.fetch_add(1, Ordering::Relaxed)
    ));
    let file = File::create_new(&tmp).map_err(io)?;
    let tmp = Temp(tmp);
    let mut child = Command::new("zstd")
        .args(["-q", "-c", "--check"])
        .stdin(Stdio::piped())
        .stdout(file.try_clone().map_err(io)?)
        .spawn()
        .map_err(io)?;
    let stream = child.stdin.take().ok_or_else(corrupt)?;
    let written = store.0.db.transaction(false, |kv| {
        let mut out = BufWriter::new(stream);
        out.write_all(MAGIC).map_err(io)?;
        let mut hash = Sha256::new();
        kv.scan(b"", &mut |k, v| {
            frame(&mut out, &mut hash, k)?;
            frame(&mut out, &mut hash, v)
        })?;
        frame(&mut out, &mut hash, &[])?;
        out.write_all(&hash.finalize())
            .and_then(|_| out.flush())
            .map_err(io)
    });
    let status = child.wait().map_err(io)?;
    written?;
    if !status.success() {
        return Err(error(
            ErrorCode::InternalError,
            "archive compression failed",
        ));
    }
    if let Some(limit) = store.1 {
        if file.metadata().map_err(io)?.len() > limit {
            return Err(error(ErrorCode::BudgetExceeded, "insufficient disk quota"));
        }
    }
    file.sync_all().map_err(io)?;
    fs::hard_link(&tmp.0, target).map_err(|e| {
        if e.kind() == std::io::ErrorKind::AlreadyExists {
            exists()
        } else {
            io(e)
        }
    })?;
    #[cfg(unix)]
    File::open(
        target
            .parent()
            .filter(|p| !p.as_os_str().is_empty())
            .unwrap_or(Path::new(".")),
    )
    .and_then(|d| d.sync_all())
    .map_err(io)?;
    Ok(result("archive_path", path))
}
pub(super) fn destination<T>(uri: &str, run: impl FnOnce(&mut dyn Kv) -> Result<T>) -> Result<T> {
    let (_, path) = uri
        .split_once(':')
        .ok_or_else(|| error(ErrorCode::SchemaInvalid, "invalid destination URI"))?;
    if Path::new(path).symlink_metadata().is_ok() {
        return Err(exists());
    }
    Db::open(uri)?.transaction(true, |kv| {
        kv.scan(b"", &mut |_, _| Err(exists()))?;
        run(kv)
    })
}
pub(super) fn restore(store: &PersistentBackend, path: &str, uri: &str) -> Result<Value> {
    let (format, config) = blueprints::config(&store.0.initial)?;
    restore_locked(path, uri, &config, &[format])?;
    if format == blueprints::CONFIG_V4 {
        // Import uses a write batch on BlobDB. Verify the staged destination
        // with a fresh reader before reporting a successful restore.
        Db::open(uri)?.transaction(false, |kv| {
            let mut working = Working::load(
                kv,
                &store.0.initial,
                decode(&kv.get(HEAD)?.ok_or_else(corrupt)?)?,
            )?;
            migration::logs(kv, &working, None)?;
            for rev in working.state.history.keys().copied().collect::<Vec<_>>() {
                working.resolve(kv, rev, None)?;
            }
            Ok(())
        })?;
    }
    Ok(result("target_uri", uri))
}
pub(super) fn restore_locked(
    path: &str,
    uri: &str,
    config: &[u8],
    formats: &[&[u8]],
) -> Result<()> {
    let mut file = File::open(path).map_err(io)?;
    // Reject corrupt or mismatched archives before creating a destination.
    // Keep the same file open and verify again during the atomic import.
    unpack(
        file.try_clone().map_err(io)?,
        config,
        formats,
        &mut |_, _| Ok(()),
    )?;
    file.rewind().map_err(io)?;
    destination(uri, |kv| {
        unpack(file, config, formats, &mut |k, v| kv.put(k, v))
    })
}
fn unpack(file: File, config: &[u8], formats: &[&[u8]], visit: &mut Visit<'_>) -> Result<()> {
    let mut child = Command::new("zstd")
        .args(["-q", "-d", "-c"])
        .stdin(file)
        .stdout(Stdio::piped())
        .spawn()
        .map_err(io)?;
    let stream = child.stdout.take().ok_or_else(corrupt)?;
    let loaded = (|| {
        let mut input = BufReader::new(stream);
        let mut magic = [0; MAGIC.len()];
        input.read_exact(&mut magic).map_err(|_| corrupt())?;
        if magic != MAGIC {
            return Err(corrupt());
        }
        let mut hash = Sha256::new();
        let mut prev = Vec::new();
        let (mut head, mut lock) = (false, false);
        loop {
            let k = read(&mut input, &mut hash)?;
            if k.is_empty() {
                break;
            }
            if k <= prev {
                return Err(corrupt());
            }
            let v = read(&mut input, &mut hash)?;
            if k.starts_with(b"config/") {
                if lock || !formats.contains(&k.as_slice()) || v != config {
                    return Err(error(
                        ErrorCode::VersionConflict,
                        "archive format, pack or bridge mismatch",
                    ));
                }
                lock = true;
            }
            if k == HEAD {
                decode::<Catalog>(&v)?;
                head = true;
            }
            visit(&k, &v)?;
            prev = k;
        }
        let mut expected = [0; 32];
        input.read_exact(&mut expected).map_err(|_| corrupt())?;
        if !head
            || !lock
            || hash.finalize()[..] != expected
            || input.read(&mut [0]).map_err(io)? != 0
        {
            return Err(corrupt());
        }
        Ok(())
    })();
    let status = child.wait().map_err(io)?;
    loaded?;
    if !status.success() {
        return Err(corrupt());
    }
    Ok(())
}

pub(super) fn copy(
    store: &PersistentBackend,
    branch: &str,
    at: Option<Revision>,
    uri: &str,
) -> Result<Value> {
    let rev = store.transaction(false, |w, kv| {
        let rev = w.state.resolve(branch, at)?;
        let state = w.state.copy_at(rev);
        destination(uri, |dest| {
            let (format, config) = blueprints::config(&store.0.initial)?;
            dest.put(format, &config)?;
            // Resolve one revision at a time, without pinning its graph in
            // the source history. Deduplicate CAS writes across revisions.
            let mut writer = Writer {
                kv: dest,
                added: BTreeSet::new(),
                strings: Vec::new(),
            };
            let mut locks = BTreeSet::new();
            let mut docs = BTreeSet::new();
            for (&r, record) in &state.history {
                if record.meta.lock_id().is_some_and(|id| locks.insert(id)) {
                    blueprints::write_objects(writer.kv, &record.meta, &mut docs)?;
                }
                writer.revision(&w.resolve(kv, r, None)?, record.undo_to)?;
            }
            let mut last_seq = 0;
            kv.scan(b"o", &mut |k, v| {
                let row: OutboxEntry = decode(v)?;
                if state.history.contains_key(&row.revision) {
                    dest.put(k, v)?;
                    last_seq = row.outbox_seq;
                }
                Ok(())
            })?;
            kv.scan(b"q", &mut |k, v| {
                let receipt = packing::read_receipt(kv, v)?;
                if state.history.contains_key(&receipt.revision) {
                    dest.put(k, &encode(&receipt)?)?;
                }
                Ok(())
            })?;
            dest.put(
                HEAD,
                &encode(&Catalog {
                    generation: 1,
                    active: state.active,
                    branches: state.branches,
                    tags: state.tags,
                    last_seq,
                })?,
            )
        })?;
        Ok(rev)
    })?;
    Ok(Value::Map(
        [
            ("target_uri".into(), Value::Str(uri.into())),
            ("revision".into(), super::super::manage::revision(rev)),
        ]
        .into(),
    ))
}
