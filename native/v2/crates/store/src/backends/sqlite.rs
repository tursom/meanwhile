//! One connection per handle. SQLite's WAL locks serialize writers across
//! handles and processes, including the read/validate phase of each write.
use super::{Kv, Result, Visit};
use meanwhile_model::{ErrorCode, KernelError};
use rusqlite::{Connection, OpenFlags, OptionalExtension, TransactionBehavior};
use std::{
    fs, io,
    path::{Path, PathBuf},
    sync::Mutex,
    time::Duration,
};

const APPLICATION: i64 = 0x4d574c44; // MWLD
const VERSION: i64 = 2;
const SCHEMA: &str =
    "CREATE TABLE records(k BLOB PRIMARY KEY, v BLOB NOT NULL) STRICT, WITHOUT ROWID";

fn sql(err: rusqlite::Error) -> KernelError {
    use rusqlite::ErrorCode::*;
    let code = match err.sqlite_error_code() {
        Some(DatabaseBusy | DatabaseLocked) => ErrorCode::VersionConflict,
        Some(DatabaseCorrupt | NotADatabase) => ErrorCode::StorageCorrupt,
        Some(TooBig) => ErrorCode::BudgetExceeded,
        _ => ErrorCode::InternalError,
    };
    KernelError::new(code, err.to_string())
}

fn invalid() -> KernelError {
    KernelError::new(ErrorCode::StorageCorrupt, "expected a v2 SQLite store")
}

fn check_path(path: &Path) -> Result<bool> {
    // Bundled SQLite enables SQLITE_USE_URI even without SQLITE_OPEN_URI.
    // URI options such as nolock=1 could bypass both path and lock checks.
    let name = path.as_os_str().as_encoded_bytes();
    if name.is_empty() || name == b":memory:" || name.starts_with(b"file:") {
        return Err(invalid());
    }
    let io_error = |e: io::Error| KernelError::new(ErrorCode::InternalError, e.to_string());
    match path.symlink_metadata() {
        Ok(meta) => {
            if !meta.is_file() {
                return Err(invalid());
            }
            // Hard links would give one database different WAL paths.
            #[cfg(unix)]
            if std::os::unix::fs::MetadataExt::nlink(&meta) != 1 {
                return Err(invalid());
            }
            if meta.len() != 0 {
                return Ok(false);
            }
        }
        Err(e) if e.kind() == io::ErrorKind::NotFound => (),
        Err(e) => return Err(io_error(e)),
    }
    // Never recover a stale journal into a new file.
    for suffix in ["-journal", "-wal", "-shm"] {
        let mut name = path.as_os_str().to_owned();
        name.push(suffix);
        match fs::symlink_metadata(name) {
            Ok(_) => return Err(invalid()),
            Err(e) if e.kind() == io::ErrorKind::NotFound => (),
            Err(e) => return Err(io_error(e)),
        }
    }
    Ok(true)
}

pub(super) struct Database {
    conn: Mutex<Connection>,
    path: PathBuf,
    pid: u32,
}

/// Never initialize or checkpoint a conversion input.
pub(super) fn offline<T>(path: &Path, run: impl FnOnce(&dyn Kv) -> Result<T>) -> Result<T> {
    if check_path(path)? {
        return Err(invalid());
    }
    // READ_ONLY alone still creates -shm and -wal sidecars. An immutable
    // reader ignores journals, so first require a checkpointed snapshot.
    for suffix in ["-wal", "-journal"] {
        let mut file = path.as_os_str().to_owned();
        file.push(suffix);
        match fs::symlink_metadata(file) {
            Err(e) if e.kind() == io::ErrorKind::NotFound => (),
            Ok(m) if m.is_file() && m.len() == 0 => (),
            _ => {
                return Err(KernelError::new(
                    ErrorCode::VersionConflict,
                    "conversion requires a checkpointed SQLite snapshot",
                ))
            }
        }
    }
    // Encode the entire path, including any '?' or '#' in a filename. Only
    // the fixed suffix below is ever interpreted as URI options.
    let mut uri = String::from("file:");
    for byte in path.as_os_str().as_encoded_bytes() {
        use std::fmt::Write;
        write!(uri, "%{byte:02X}").unwrap();
    }
    uri.push_str("?immutable=1");
    let mut conn = Connection::open_with_flags(
        uri,
        OpenFlags::SQLITE_OPEN_READ_ONLY
            | OpenFlags::SQLITE_OPEN_URI
            | OpenFlags::SQLITE_OPEN_NO_MUTEX
            | OpenFlags::SQLITE_OPEN_NOFOLLOW,
    )
    .map_err(sql)?;
    conn.execute_batch("PRAGMA trusted_schema=OFF")
        .map_err(sql)?;
    let tx = conn.transaction().map_err(sql)?;
    check_schema(&tx, false)?;
    run(&Rows {
        conn: &tx,
        write: false,
    })
}

fn check_schema(tx: &Connection, fresh: bool) -> Result<()> {
    let app: i64 = tx
        .query_row("PRAGMA application_id", [], |r| r.get(0))
        .map_err(sql)?;
    let version: i64 = tx
        .query_row("PRAGMA user_version", [], |r| r.get(0))
        .map_err(sql)?;
    if fresh && app == 0 && version == 0 {
        let empty: bool = tx
            .query_row("SELECT NOT EXISTS(SELECT 1 FROM sqlite_schema)", [], |r| {
                r.get(0)
            })
            .map_err(sql)?;
        if !empty {
            return Err(invalid());
        }
        tx.execute_batch(SCHEMA).map_err(sql)?;
        tx.pragma_update(None, "application_id", APPLICATION)
            .map_err(sql)?;
        tx.pragma_update(None, "user_version", VERSION)
            .map_err(sql)?;
        return Ok(());
    }
    if app != APPLICATION || version != VERSION {
        return Err(invalid());
    }
    let matches: bool = tx
        .query_row(
            "SELECT count(*)=1 AND min(sql)=? FROM sqlite_schema WHERE name NOT GLOB 'sqlite_*'",
            [SCHEMA],
            |r| r.get(0),
        )
        .map_err(sql)?;
    if !matches {
        return Err(invalid());
    }
    Ok(())
}

impl Database {
    pub(super) fn open(path: &Path) -> Result<Self> {
        let fresh = check_path(path)?;
        let mut flags = OpenFlags::SQLITE_OPEN_READ_WRITE
            | OpenFlags::SQLITE_OPEN_NO_MUTEX
            | OpenFlags::SQLITE_OPEN_NOFOLLOW;
        if fresh {
            flags |= OpenFlags::SQLITE_OPEN_CREATE;
        }
        let mut conn = Connection::open_with_flags(path, flags).map_err(sql)?;
        conn.busy_timeout(Duration::from_secs(5)).map_err(sql)?;
        conn.execute_batch("PRAGMA trusted_schema=OFF; PRAGMA synchronous=FULL;")
            .map_err(sql)?;

        // Recheck the format under SQLite's writer lock in case two handles
        // raced to initialize. Don't change the journal mode of foreign files.
        let tx = conn
            .transaction_with_behavior(TransactionBehavior::Immediate)
            .map_err(sql)?;
        check_schema(&tx, fresh)?;
        tx.commit().map_err(sql)?;
        let mode: String = conn
            .query_row("PRAGMA journal_mode=WAL", [], |r| r.get(0))
            .map_err(sql)?;
        if !mode.eq_ignore_ascii_case("wal") {
            return Err(KernelError::new(
                ErrorCode::InternalError,
                "SQLite WAL unavailable",
            ));
        }
        Ok(Self {
            conn: Mutex::new(conn),
            path: path.to_owned(),
            pid: std::process::id(),
        })
    }

    pub(super) fn transaction<T>(
        &self,
        write: bool,
        limit: Option<u64>,
        run: impl FnOnce(&mut dyn Kv) -> Result<T>,
    ) -> Result<T> {
        if self.pid != std::process::id() {
            return Err(KernelError::new(
                ErrorCode::InternalError,
                "SQLite handle inherited across fork",
            ));
        }
        let mut conn = self.conn.lock().map_err(|_| {
            KernelError::new(ErrorCode::InternalError, "SQLite connection poisoned")
        })?;
        let behavior = if write {
            TransactionBehavior::Immediate
        } else {
            TransactionBehavior::Deferred
        };
        let tx = conn.transaction_with_behavior(behavior).map_err(sql)?;
        if !write {
            // BEGIN DEFERRED alone does not pin the WAL snapshot.
            tx.query_row("SELECT EXISTS(SELECT 1 FROM records)", [], |_| Ok(()))
                .map_err(sql)?;
        }
        // rusqlite rolls back on drop, including callback and COMMIT errors.
        let result = run(&mut Rows { conn: &tx, write })?;
        if let Some(bytes) = limit.filter(|_| write) {
            if !fits(&tx, &self.path, bytes)? {
                tx.rollback().map_err(sql)?;
                // Rollback hides uncommitted frames but does not shrink the
                // WAL. Reclaim them before returning control to the host.
                conn.execute_batch("PRAGMA wal_checkpoint(TRUNCATE)")
                    .map_err(sql)?;
                return Err(KernelError::new(
                    ErrorCode::BudgetExceeded,
                    "insufficient disk quota",
                ));
            }
        }
        tx.commit().map_err(sql)?;
        Ok(result)
    }
}

// Bound the files *after* COMMIT, including a possible auto-checkpoint.
// The bundled SQLite VFS uses powersafe overwrite (no sector padding),
// a 32-byte WAL header, 24-byte frame headers and 32 KiB wal-index regions
// holding 4062 frames in the first region and 4096 thereafter.
fn fits(tx: &Connection, path: &Path, limit: u64) -> Result<bool> {
    let size = |suffix: &str| {
        let mut name = path.as_os_str().to_owned();
        name.push(suffix);
        fs::metadata(name)
            .map(|m| m.len())
            .map_err(|e| KernelError::new(ErrorCode::InternalError, e.to_string()))
    };
    let pages: u64 = tx
        .query_row("PRAGMA page_count", [], |row| row.get(0))
        .map_err(sql)?;
    let page: u64 = tx
        .query_row("PRAGMA page_size", [], |row| row.get(0))
        .map_err(sql)?;
    let main = size("")?;
    let checkpoint: u64 = tx
        .query_row("PRAGMA wal_autocheckpoint", [], |row| row.get(0))
        .map_err(sql)?;
    let bound = |dirty: u64| -> Result<u64> {
        let wal = size("-wal")?.max(32) + dirty * (page + 24);
        let frames = (wal - 32).div_ceil(page + 24);
        let regions = (frames + 34).div_ceil(4096);
        let shm = size("-shm")?;
        // Unix can map regions in pairs on systems with 64 KiB pages.
        let required = regions * 32768;
        let index = if required > shm {
            required.next_multiple_of(65536)
        } else {
            shm
        };
        // Below the automatic checkpoint threshold, the database grows
        // only on last close, when the WAL disappears. Otherwise both
        // files may occupy their full size at once.
        let files = if frames < checkpoint {
            (main + wal).max(pages * page)
        } else {
            main.max(pages * page) + wal
        };
        Ok(files + index)
    };
    // Each remaining dirty page can append at most one frame. Usually
    // even the whole database fits, so avoid disturbing normal WAL writes.
    if bound(pages)? <= limit {
        return Ok(true);
    }
    if pages * page > limit {
        return Ok(false);
    }
    // No live statements or blobs remain after the callback. Flush all
    // unpinned pages within the rollback boundary. Only page 1 can still
    // be pinned, and SQLite always needs one frame for the commit marker.
    tx.cache_flush().map_err(sql)?;
    Ok(bound(1)? <= limit)
}

struct Rows<'a> {
    conn: &'a Connection,
    write: bool,
}

impl Kv for Rows<'_> {
    fn get(&self, key: &[u8]) -> Result<Option<Vec<u8>>> {
        self.conn
            .prepare_cached("SELECT v FROM records WHERE k=?")
            .map_err(sql)?
            .query_row([key], |r| r.get(0))
            .optional()
            .map_err(sql)
    }

    fn put(&mut self, key: &[u8], value: &[u8]) -> Result<()> {
        if !self.write {
            return Err(KernelError::new(
                ErrorCode::InternalError,
                "read-only transaction",
            ));
        }
        self.conn
            .prepare_cached(
                "INSERT INTO records VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
            )
            .map_err(sql)?
            .execute([key, value])
            .map_err(sql)?;
        Ok(())
    }

    fn scan(&self, prefix: &[u8], visit: &mut Visit<'_>) -> Result<()> {
        let mut stmt = self
            .conn
            .prepare_cached("SELECT k,v FROM records WHERE k>=? ORDER BY k")
            .map_err(sql)?;
        let mut rows = stmt.query([prefix]).map_err(sql)?;
        while let Some(row) = rows.next().map_err(sql)? {
            let key = row
                .get_ref(0)
                .map_err(sql)?
                .as_blob()
                .map_err(|_| invalid())?;
            if !key.starts_with(prefix) {
                break;
            }
            let value = row
                .get_ref(1)
                .map_err(sql)?
                .as_blob()
                .map_err(|_| invalid())?;
            visit(key, value)?;
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn limited_transaction_accounts_for_wal_and_checkpoint_before_commit() -> Result<()> {
        for threshold in [1, 1000] {
            let dir = tempfile::tempdir().unwrap();
            let path = dir.path().join("store");
            let db = Database::open(&path)?;
            db.conn
                .lock()
                .unwrap()
                .pragma_update(None, "wal_autocheckpoint", threshold)
                .map_err(sql)?;
            let usage = || {
                fs::read_dir(dir.path())
                    .unwrap()
                    .map(|entry| entry.unwrap().metadata().unwrap().len())
                    .sum::<u64>()
            };
            let value = vec![1; 128 * 1024];
            // The main file alone fits. With a checkpoint the newly written
            // pages must fit both in the main file and in the retained WAL.
            let limit = 200 * 1024;
            let result = db.transaction(true, Some(limit), |tx| tx.put(b"row", &value));
            if threshold == 1 {
                assert_eq!(result.unwrap_err().code, ErrorCode::BudgetExceeded);
                assert_eq!(db.transaction(false, None, |tx| tx.get(b"row"))?, None);
            } else {
                result?;
            }
            assert!(usage() <= limit);
            drop(db);
            assert!(usage() <= limit);
            let reopened = Database::open(&path)?;
            let row = reopened.transaction(false, None, |tx| tx.get(b"row"))?;
            assert_eq!(row, (threshold != 1).then_some(value));
            assert!(usage() <= limit);
        }
        Ok(())
    }

    #[test]
    fn wal_pins_reads_and_reserves_writes_before_the_callback() -> Result<()> {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("store");
        let db = Database::open(&path)?;
        let other = Database::open(&path)?;
        other
            .conn
            .lock()
            .unwrap()
            .busy_timeout(Duration::ZERO)
            .map_err(sql)?;
        db.transaction(false, None, |view| {
            other.transaction(true, None, |tx| tx.put(b"key", b"new"))?;
            assert_eq!(view.get(b"key")?, None);
            assert!(view.put(b"key", b"rejected").is_err());
            Ok(())
        })?;
        db.transaction(true, None, |tx| {
            let busy = other.transaction(true, None, |_| Ok(())).unwrap_err();
            assert_eq!(busy.code, ErrorCode::VersionConflict);
            assert_eq!(tx.get(b"key")?.as_deref(), Some(b"new".as_slice()));
            Ok(())
        })
    }

    #[test]
    fn unrelated_sqlite_file_keeps_its_journal_and_schema() -> Result<()> {
        assert!(Database::open(Path::new(":memory:")).is_err());
        assert!(Database::open(Path::new("file::memory:?nolock=1")).is_err());
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("foreign");
        Connection::open(&path)
            .map_err(sql)?
            .execute_batch("CREATE TABLE unrelated(k); PRAGMA user_version=1;")
            .map_err(sql)?;
        let before = fs::read(&path).unwrap();
        assert!(Database::open(&path).is_err());
        assert_eq!(before, fs::read(path).unwrap());
        Ok(())
    }
}
