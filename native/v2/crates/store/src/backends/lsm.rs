//! One RocksDB owner per canonical directory, shared until the last close.
use super::{Kv, Result, Visit};
use meanwhile_model::{ErrorCode, KernelError};
use rocksdb::{
    BlockBasedOptions, Cache, Options, PrefixRange, ReadOptions, Snapshot, WriteBatch,
    WriteBufferManager, WriteOptions, DB,
};
use std::{
    collections::HashMap,
    fs::{self, File},
    io::{self, Read, Seek, Write},
    path::{Path, PathBuf},
    sync::{
        atomic::{AtomicU32, Ordering},
        Arc, Condvar, LazyLock, Mutex, Weak,
    },
};

const FORMAT: &[u8] = b"meanwhile.lsm/2 blobdb\n";
const WRITE_BUFFER: usize = 16 << 20;
static HOST_PID: AtomicU32 = AtomicU32::new(0);
static SLOTS: LazyLock<Mutex<HashMap<PathBuf, Weak<Shared>>>> = LazyLock::new(Mutex::default);
static CHANGED: Condvar = Condvar::new();

// Independent process-wide budgets. Never stall all writers on memtables
// held by other, possibly idle, databases.
static BLOCK_CACHE: LazyLock<Cache> = LazyLock::new(|| Cache::new_lru_cache(64 << 20));
static WRITE_BUFFERS: LazyLock<WriteBufferManager> =
    LazyLock::new(|| WriteBufferManager::new_write_buffer_manager(48 << 20, false));

fn check_process() -> Result<()> {
    // Check before touching any inherited lock, including LazyLock initialization.
    let pid = std::process::id();
    if HOST_PID
        .compare_exchange(0, pid, Ordering::Relaxed, Ordering::Relaxed)
        .is_err_and(|owner| owner != pid)
    {
        return Err(KernelError::new(
            ErrorCode::InternalError,
            "cannot inherit BlobDB across fork",
        ));
    }
    Ok(())
}

fn rocks(err: rocksdb::Error) -> KernelError {
    use rocksdb::ErrorKind::*;
    let code = match err.kind() {
        Corruption => ErrorCode::StorageCorrupt,
        Busy | TimedOut | TryAgain => ErrorCode::VersionConflict,
        _ => ErrorCode::InternalError,
    };
    KernelError::new(code, err.into_string())
}

fn io(err: io::Error) -> KernelError {
    KernelError::new(ErrorCode::InternalError, err.to_string())
}

fn invalid() -> KernelError {
    KernelError::new(ErrorCode::StorageCorrupt, "expected a v2 BlobDB directory")
}

fn poisoned<T>(_: std::sync::PoisonError<T>) -> KernelError {
    KernelError::new(ErrorCode::InternalError, "BlobDB lock poisoned")
}

// A dead weak entry reserves the path during open or shutdown. Release it
// even on a failed open, without holding the registry mutex during DB I/O.
struct Registration(PathBuf);

impl Drop for Registration {
    fn drop(&mut self) {
        SLOTS
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .remove(&self.0);
        CHANGED.notify_all();
    }
}

struct LockedMarker(File);

impl Drop for LockedMarker {
    fn drop(&mut self) {
        // A concurrent fork can keep a duplicate descriptor alive until exec.
        // Release the lock before the registration allows another open.
        let _ = self.0.unlock();
    }
}

struct Shared {
    db: DB,
    writer: Mutex<()>,
    // Field order keeps the file lock and registration through DB shutdown.
    marker: Mutex<LockedMarker>,
    registration: Registration,
}
impl Drop for Shared {
    fn drop(&mut self) {
        // Keep recovery bounded on reopen. The synchronous WAL already
        // guarantees durability if the final memtable flush fails.
        let _ = self.db.flush();
    }
}

fn validate(path: &Path, marker: &mut File) -> Result<()> {
    let current = path
        .join("WORLDSTORE")
        .symlink_metadata()
        .map_err(|_| invalid())?;
    let data = path.join("data");
    if !current.is_file()
        || current.len() != FORMAT.len() as u64
        || !data.symlink_metadata().is_ok_and(|m| m.is_dir())
        || !data
            .join("CURRENT")
            .symlink_metadata()
            .is_ok_and(|m| m.is_file())
    {
        return Err(invalid());
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        let locked = marker.metadata().map_err(io)?;
        if (current.dev(), current.ino()) != (locked.dev(), locked.ino()) || current.nlink() != 1 {
            return Err(invalid());
        }
    }
    let mut bytes = [0; FORMAT.len()];
    marker
        .rewind()
        .and_then(|_| marker.read_exact(&mut bytes))
        .map_err(io)?;
    if bytes.as_slice() != FORMAT {
        return Err(invalid());
    }
    Ok(())
}

// RocksDB appends names like "/LOG", which Windows rejects on verbatim paths.
// Keep the canonical registry key and verify the Win32 spelling names the same directory.
#[cfg(windows)]
fn rocks_directory(path: &Path) -> Result<PathBuf> {
    let unsupported = || {
        KernelError::new(
            ErrorCode::InternalError,
            "BlobDB directory has no equivalent Win32 path",
        )
    };
    let name = path.to_str().ok_or_else(unsupported)?;
    let normal = if let Some(share) = name.strip_prefix(r"\\?\UNC\") {
        PathBuf::from(format!(r"\\{share}"))
    } else if let Some(drive) = name.strip_prefix(r"\\?\") {
        if !Path::new(drive).is_absolute() {
            return Err(unsupported());
        }
        PathBuf::from(drive)
    } else {
        return Ok(path.to_owned());
    };
    if normal.canonicalize().map_err(io)? != path {
        return Err(unsupported());
    }
    Ok(normal)
}

impl Shared {
    fn open(registration: Registration) -> Result<Arc<Self>> {
        let path = &registration.0;
        #[cfg(windows)]
        let data = rocks_directory(path)?.join("data");
        #[cfg(not(windows))]
        let data = path.join("data");
        let create = fs::read_dir(path).map_err(io)?.next().is_none();
        let marker_path = path.join("WORLDSTORE");
        if !create && !marker_path.symlink_metadata().is_ok_and(|m| m.is_file()) {
            return Err(invalid());
        }
        let marker = File::options()
            .read(true)
            .write(true)
            .create_new(create)
            .open(marker_path)
            .map_err(io)?;
        marker
            .try_lock()
            .map_err(|_| KernelError::new(ErrorCode::VersionConflict, "BlobDB directory in use"))?;
        let mut locked = LockedMarker(marker);
        let marker = &mut locked.0;
        if !create {
            validate(path, marker)?;
        }

        let mut table = BlockBasedOptions::default();
        table.set_block_cache(&BLOCK_CACHE);
        let mut opts = Options::default();
        opts.set_block_based_table_factory(&table);
        opts.set_write_buffer_manager(&WRITE_BUFFERS);
        opts.create_if_missing(create);
        opts.set_error_if_exists(create);
        opts.set_compression_type(rocksdb::DBCompressionType::None);
        opts.set_write_buffer_size(WRITE_BUFFER);
        opts.set_enable_blob_files(true);
        opts.set_min_blob_size(4096);
        opts.set_enable_blob_gc(false); // Historical CAS keys stay live.
        opts.set_keep_log_file_num(2);
        opts.set_log_level(rocksdb::LogLevel::Warn);
        let db = DB::open(&opts, data).map_err(rocks)?;
        if create {
            marker
                .write_all(FORMAT)
                .and_then(|_| marker.sync_all())
                .map_err(io)?;
            #[cfg(unix)]
            File::open(path)
                .and_then(|dir| dir.sync_all())
                .map_err(io)?;
        }
        Ok(Arc::new(Self {
            db,
            writer: Mutex::new(()),
            marker: Mutex::new(locked),
            registration,
        }))
    }
}

pub(super) struct Database(Arc<Shared>);

/// Conversion inputs are stopped copies. Avoid log rotation, flushing and
/// creation of missing databases by using the read-only RocksDB entry point.
pub(super) fn offline<T>(path: &Path, run: impl FnOnce(&dyn Kv) -> Result<T>) -> Result<T> {
    check_process()?;
    if !path.symlink_metadata().is_ok_and(|m| m.is_dir()) {
        return Err(invalid());
    }
    let mut marker = File::open(path.join("WORLDSTORE")).map_err(|_| invalid())?;
    marker
        .try_lock_shared()
        .map_err(|_| KernelError::new(ErrorCode::VersionConflict, "BlobDB directory in use"))?;
    validate(path, &mut marker)?;
    let mut opts = Options::default();
    opts.set_enable_blob_files(true);
    let db = DB::open_for_read_only(&opts, path.join("data"), false).map_err(rocks)?;
    let rows = Rows {
        snapshot: db.snapshot(),
        batch: None,
    };
    run(&rows)
}

impl Drop for Database {
    fn drop(&mut self) {
        if HOST_PID.load(Ordering::Relaxed) != std::process::id() {
            // RocksDB shutdown would wait for background threads lost at fork.
            // Leave the inherited owner for the OS to reclaim at child exit.
            std::mem::forget(self.0.clone());
        }
    }
}

impl Database {
    pub(super) fn open(path: &Path) -> Result<Self> {
        check_process()?;
        match fs::create_dir(path) {
            Ok(()) => (),
            Err(e) if e.kind() == io::ErrorKind::AlreadyExists => (),
            Err(e) => return Err(io(e)),
        }
        if !path.symlink_metadata().map_err(io)?.is_dir() {
            return Err(invalid());
        }
        let key = path.canonicalize().map_err(io)?;
        let mut slots = SLOTS.lock().map_err(poisoned)?;
        while let Some(entry) = slots.get(&key) {
            if let Some(shared) = entry.upgrade() {
                drop(slots);
                validate(&key, &mut shared.marker.lock().map_err(poisoned)?.0)?;
                return Ok(Self(shared));
            }
            slots = CHANGED.wait(slots).map_err(poisoned)?;
        }
        slots.insert(key.clone(), Weak::new());
        drop(slots);
        let shared = Shared::open(Registration(key))?;
        SLOTS
            .lock()
            .map_err(poisoned)?
            .insert(shared.registration.0.clone(), Arc::downgrade(&shared));
        CHANGED.notify_all();
        Ok(Self(shared))
    }

    pub(super) fn transaction<T>(
        &self,
        write: bool,
        limit: Option<u64>,
        run: impl FnOnce(&mut dyn Kv) -> Result<T>,
    ) -> Result<T> {
        check_process()?;
        // Serialize validation through durable publication. Readers pin their
        // own snapshot and never wait on this writer mutex.
        let _writer = if write {
            Some(self.0.writer.lock().map_err(poisoned)?)
        } else {
            None
        };
        let mut rows = Rows {
            snapshot: self.0.db.snapshot(),
            batch: write.then(WriteBatch::default),
        };
        let result = run(&mut rows)?;
        if let Some(batch) = rows.batch.filter(|batch| !batch.is_empty()) {
            let remaining = match limit {
                Some(bytes) => bytes.checked_sub(wal_budget(&batch)).ok_or_else(|| {
                    KernelError::new(ErrorCode::BudgetExceeded, "insufficient disk quota")
                })?,
                None => u64::MAX,
            };
            let mut opts = WriteOptions::default();
            opts.set_sync(true);
            self.0.db.write_opt(batch, &opts).map_err(rocks)?;
            // Retire WAL reservations before they crowd out the next write.
            // Only consult the memtable size under pressure. The synced batch
            // is already durable, so maintenance cannot turn success into a
            // reported rejection. The next measurement charges any retained WAL.
            if remaining < 2 * WRITE_BUFFER as u64 {
                let pending = self
                    .0
                    .db
                    .property_int_value(rocksdb::properties::CUR_SIZE_ACTIVE_MEM_TABLE);
                if matches!(pending, Ok(Some(size)) if size >= (remaining / 2).max(256 << 10)) {
                    let _ = self.0.db.flush();
                }
            }
        }
        Ok(result)
    }
}

// Bound the encoded batch before write_opt publishes any keys. A WAL record
// may start at the end of a 32 KiB block. Allow for that trailer, fragment
// headers (including recyclable headers) and internal keys on table flush.
fn wal_budget(batch: &WriteBatch) -> u64 {
    let bytes = batch.size_in_bytes() as u64;
    let fragments = bytes.div_ceil(32768 - 16) + 1;
    bytes + 16 * (fragments + 1) + 32 * batch.len() as u64
}

struct Rows<'a> {
    snapshot: Snapshot<'a>,
    batch: Option<WriteBatch>,
}

impl Kv for Rows<'_> {
    fn get(&self, key: &[u8]) -> Result<Option<Vec<u8>>> {
        self.snapshot.get(key).map_err(rocks)
    }

    fn put(&mut self, key: &[u8], value: &[u8]) -> Result<()> {
        let batch = self
            .batch
            .as_mut()
            .ok_or_else(|| KernelError::new(ErrorCode::InternalError, "read-only transaction"))?;
        batch.put(key, value);
        Ok(())
    }

    fn scan(&self, prefix: &[u8], visit: &mut Visit<'_>) -> Result<()> {
        let mut opts = ReadOptions::default();
        opts.set_iterate_range(PrefixRange(prefix));
        let mut it = self.snapshot.raw_iterator_opt(opts);
        it.seek_to_first();
        while let Some((key, value)) = it.item() {
            visit(key, value)?;
            it.next();
        }
        it.status().map_err(rocks)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn databases_share_memory_but_not_keys() -> Result<()> {
        let dir = tempfile::tempdir().unwrap();
        let a = Database::open(&dir.path().join("a"))?;
        let b = Database::open(&dir.path().join("b"))?;
        assert_eq!(WRITE_BUFFERS.get_buffer_size(), 48 << 20);
        for (db, byte) in [(&a, 1), (&b, 2)] {
            assert_eq!(
                db.0.db
                    .property_int_value(rocksdb::properties::BLOCK_CACHE_CAPACITY)
                    .map_err(rocks)?,
                Some(64 << 20)
            );
            db.transaction(true, None, |tx| {
                tx.put(b"inline", &[byte; 3072])?;
                tx.put(b"blob", &vec![byte; 128 << 10])
            })?;
        }
        // Other tests can use the same budgets concurrently, so check lower bounds.
        assert!(WRITE_BUFFERS.get_usage() >= 2 * (128 << 10));
        a.0.db.flush().map_err(rocks)?;
        b.0.db.flush().map_err(rocks)?;
        {
            let left = a.0.db.get_pinned(b"inline").map_err(rocks)?.unwrap();
            let right = b.0.db.get_pinned(b"inline").map_err(rocks)?.unwrap();
            assert_eq!(&*left, &[1; 3072]);
            assert_eq!(&*right, &[2; 3072]);
            assert!(BLOCK_CACHE.get_pinned_usage() >= left.len() + right.len());
        }
        drop(a);
        let reopened = Database::open(&dir.path().join("a"))?;
        for (db, byte) in [(&reopened, 1), (&b, 2)] {
            db.transaction(false, None, |tx| {
                assert_eq!(tx.get(b"inline")?, Some(vec![byte; 3072]));
                assert_eq!(tx.get(b"blob")?, Some(vec![byte; 128 << 10]));
                Ok(())
            })?;
        }
        Ok(())
    }

    #[test]
    fn opens_v2_tables_written_before_memory_sharing() -> Result<()> {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path();
        fs::write(path.join("WORLDSTORE"), b"meanwhile.lsm/2 blobdb\n").map_err(io)?;
        {
            let mut opts = Options::default();
            opts.create_if_missing(true);
            opts.set_compression_type(rocksdb::DBCompressionType::None);
            opts.set_enable_blob_files(true);
            opts.set_min_blob_size(4096);
            let db = DB::open(&opts, path.join("data")).map_err(rocks)?;
            db.put(b"inline", b"old").map_err(rocks)?;
            db.put(b"blob", [42; 8192]).map_err(rocks)?;
            db.flush().map_err(rocks)?;
        }
        Database::open(path)?.transaction(false, None, |tx| {
            assert_eq!(tx.get(b"inline")?.unwrap(), b"old");
            assert_eq!(tx.get(b"blob")?, Some(vec![42; 8192]));
            Ok(())
        })
    }

    #[test]
    fn limit_checks_the_complete_write_batch_before_publication() -> Result<()> {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("store");
        let db = Database::open(&path)?;
        let value = vec![42; 128 * 1024];
        let write = |tx: &mut dyn Kv| {
            tx.put(b"head", b"new")?;
            tx.put(b"receipt", &value)
        };
        let mut batch = WriteBatch::default();
        batch.put(b"head", b"new");
        batch.put(b"receipt", &value);
        let budget = wal_budget(&batch);
        assert!(budget > batch.size_in_bytes() as u64);
        let err = db.transaction(true, Some(budget - 1), write).unwrap_err();
        assert_eq!(err.code, ErrorCode::BudgetExceeded);
        drop(db);
        let db = Database::open(&path)?;
        db.transaction(false, None, |view| {
            assert_eq!(view.get(b"head")?, None);
            assert_eq!(view.get(b"receipt")?, None);
            Ok(())
        })?;
        db.transaction(true, Some(budget), write)?;
        drop(db);
        Database::open(&path)?.transaction(false, None, |view| {
            assert_eq!(view.get(b"head")?.unwrap(), b"new");
            assert_eq!(view.get(b"receipt")?.unwrap(), value);
            Ok(())
        })
    }

    #[test]
    fn slots_share_a_writer_and_pin_independent_read_snapshots() -> Result<()> {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("store");
        let db = Database::open(&path)?;
        let other = Database::open(&path.join("."))?;
        assert!(Arc::ptr_eq(&db.0, &other.0));
        let value = vec![42; 8192];
        db.transaction(false, None, |view| {
            other.transaction(true, None, |tx| {
                tx.put(b"\xff\0", b"a")?;
                tx.put(b"\xff", &value)?;
                tx.put(b"\xfe", b"b")
            })?;
            assert_eq!(view.get(b"\xff")?, None);
            assert!(view.put(b"\xff", b"rejected").is_err());
            Ok(())
        })?;
        db.0.db.flush().map_err(rocks)?;
        assert!(fs::read_dir(path.join("data")).map_err(io)?.any(|entry| {
            entry
                .unwrap()
                .path()
                .extension()
                .is_some_and(|ext| ext == "blob")
        }));
        drop((db, other));
        Database::open(&path)?.transaction(false, None, |view| {
            let mut keys = Vec::new();
            view.scan(b"\xff", &mut |key, _| {
                keys.push(key.to_vec());
                Ok(())
            })?;
            assert_eq!(keys, [b"\xff".to_vec(), b"\xff\0".to_vec()]);
            assert_eq!(view.get(b"\xff")?, Some(value));
            Ok(())
        })
    }

    #[cfg(unix)]
    #[test]
    fn last_close_unlocks_even_with_a_duplicated_descriptor() -> Result<()> {
        let dir = tempfile::tempdir().unwrap();
        let db = Database::open(dir.path())?;
        // Model a concurrent process spawn between fork and exec.
        let inherited = db.0.marker.lock().unwrap().0.try_clone().map_err(io)?;
        drop(db);
        let reopened = Database::open(dir.path())?;
        drop(inherited);
        drop(reopened);
        Ok(())
    }

    #[test]
    fn refuses_foreign_directories_and_releases_failed_reservations() -> Result<()> {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path();
        fs::write(path.join("CURRENT"), b"foreign").map_err(io)?;
        assert!(Database::open(path).is_err());
        assert!(!path.join("WORLDSTORE").exists());
        fs::remove_file(path.join("CURRENT")).map_err(io)?;
        let db = Database::open(path)?;
        let marker = File::options()
            .read(true)
            .write(true)
            .open(path.join("WORLDSTORE"))
            .map_err(io)?;
        assert!(marker.try_lock().is_err());
        drop(db);
        marker.try_lock().unwrap();
        assert!(Database::open(path).is_err());
        marker.unlock().map_err(io)?;
        Database::open(path)?;
        Ok(())
    }
}
