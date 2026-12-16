//! Private adapter for immutable blocks and mutable references. A single transaction
//! covers both. No connection, address or SQL crosses the WorldStore boundary.
use crate::{Error, Result};
use std::{collections::BTreeMap, ops::ControlFlow};

#[cfg(feature = "lsm")]
pub(crate) mod lsm;

pub(crate) type Visitor<'a> = dyn FnMut(&[u8], &[u8]) -> Result<ControlFlow<()>> + 'a;

/// Half-open byte range, in key order. Visitors may stop the scan at any row.
#[derive(Clone, Copy)]
pub(crate) struct Scan<'a> {
    pub start: &'a [u8],
    pub end: &'a [u8],
    pub reverse: bool,
}

pub(crate) trait Records {
    fn scan(&self, range: Scan<'_>, visit: &mut Visitor<'_>) -> Result<()>;
    fn get(&self, key: &[u8]) -> Result<Option<Vec<u8>>>;
    fn put(&mut self, key: &[u8], bytes: &[u8]) -> Result<()>;
    fn required(&self, key: &[u8]) -> Result<Vec<u8>> {
        self.get(key)?.ok_or(Error::Missing)
    }
}

pub(crate) trait Backend {
    fn transaction<T>(
        &mut self,
        write: bool,
        f: impl FnOnce(&mut dyn Records) -> Result<T>,
    ) -> Result<T>;
}

pub(crate) type Rows = BTreeMap<Vec<u8>, Vec<u8>>;
#[derive(Default)]
pub(crate) struct Memory(Rows);

struct Overlay<'a> {
    base: &'a dyn Records,
    edits: Rows,
}

fn range_rows<'a>(
    rows: &'a Rows,
    range: Scan<'_>,
) -> impl Iterator<Item = (&'a Vec<u8>, &'a Vec<u8>)> {
    use std::ops::Bound::{Excluded, Included};
    let mut it = rows.range::<[u8], _>((Included(range.start), Excluded(range.end)));
    std::iter::from_fn(move || {
        if range.reverse {
            it.next_back()
        } else {
            it.next()
        }
    })
}

/// Merge sorted streams without cloning the write set. A pending value shadows
/// the committed value, including when the scan ends on that exact key.
fn scan_overlay(
    range: Scan<'_>,
    edits: &Rows,
    visit: &mut Visitor<'_>,
    base: impl FnOnce(&mut Visitor<'_>) -> Result<()>,
) -> Result<()> {
    let mut pending = range_rows(edits, range).peekable();
    let mut stopped = false;
    base(&mut |key, value| {
        while let Some(&(k, v)) = pending.peek() {
            let order = if range.reverse {
                key.cmp(k.as_slice())
            } else {
                k.as_slice().cmp(key)
            };
            if order.is_gt() {
                break;
            }
            pending.next();
            if visit(k, v)?.is_break() {
                stopped = true;
                return Ok(ControlFlow::Break(()));
            }
            if order.is_eq() {
                return Ok(ControlFlow::Continue(()));
            }
        }
        let flow = visit(key, value)?;
        stopped = flow.is_break();
        Ok(flow)
    })?;
    if !stopped {
        for (k, v) in pending {
            if visit(k, v)?.is_break() {
                break;
            }
        }
    }
    Ok(())
}

impl Records for Rows {
    fn scan(&self, range: Scan<'_>, visit: &mut Visitor<'_>) -> Result<()> {
        for (k, v) in range_rows(self, range) {
            if visit(k, v)?.is_break() {
                break;
            }
        }
        Ok(())
    }
    fn get(&self, key: &[u8]) -> Result<Option<Vec<u8>>> {
        Ok(BTreeMap::get(self, key).cloned())
    }
    fn put(&mut self, key: &[u8], value: &[u8]) -> Result<()> {
        self.insert(key.to_vec(), value.to_vec());
        Ok(())
    }
}

impl Records for Overlay<'_> {
    fn scan(&self, range: Scan<'_>, visit: &mut Visitor<'_>) -> Result<()> {
        scan_overlay(range, &self.edits, visit, |visitor| {
            self.base.scan(range, visitor)
        })
    }
    fn get(&self, key: &[u8]) -> Result<Option<Vec<u8>>> {
        if let Some(value) = self.edits.get(key) {
            Ok(Some(value.clone()))
        } else {
            self.base.get(key)
        }
    }
    fn put(&mut self, key: &[u8], bytes: &[u8]) -> Result<()> {
        self.edits.insert(key.to_vec(), bytes.to_vec());
        Ok(())
    }
}

impl Backend for Memory {
    fn transaction<T>(
        &mut self,
        write: bool,
        f: impl FnOnce(&mut dyn Records) -> Result<T>,
    ) -> Result<T> {
        let mut tx = Overlay {
            base: &self.0,
            edits: Rows::new(),
        };
        let result = f(&mut tx)?;
        if write {
            self.0.extend(tx.edits);
        }
        Ok(result)
    }
}

#[cfg(feature = "sqlite")]
pub(crate) mod sqlite {
    use super::*;
    use rusqlite::{
        Connection, DropBehavior, OpenFlags, OptionalExtension, TransactionBehavior, MAIN_DB,
    };
    use std::{fs, path::Path, time::Duration};

    mod branches;

    pub(crate) struct Sqlite {
        conn: Connection,
        outer: Outer,
        workspace: Option<Workspace>,
    }

    // Pin C by value. F replacements get new rowids and retain their previous
    // versions. The same fence hides all later inserts, including T. No SQLite
    // transaction survives a workspace call back to the host.
    struct Workspace {
        writable: bool,
        catalog: Vec<u8>,
        fence: i64,
        changes: Rows,
    }

    impl Workspace {
        fn baseline(conn: &Connection) -> Result<(Vec<u8>, i64)> {
            Ok(conn.query_row(
                "SELECT v, (SELECT max(rowid) FROM records) FROM records WHERE k=?",
                [b"C"],
                |row| Ok((row.get(0)?, row.get(1)?)),
            )?)
        }

        fn publish(self, conn: &mut Connection) -> Result<()> {
            if self.changes.is_empty() {
                return Ok(());
            }
            let tx = conn.transaction_with_behavior(TransactionBehavior::Immediate)?;
            if Self::baseline(&tx)? != (self.catalog, self.fence) {
                return Err(Error::Conflict("workspace changed before publication"));
            }
            let mut rows = SqlRows(&tx, Some(self.fence));
            for (key, bytes) in self.changes {
                rows.put(&key, &bytes)?;
            }
            tx.commit()?;
            Ok(())
        }
    }

    struct Snapshot<'a>(&'a Connection, &'a Workspace);

    impl Records for Snapshot<'_> {
        fn get(&self, key: &[u8]) -> Result<Option<Vec<u8>>> {
            if let Some(v) = self.1.changes.get(key) {
                return Ok(Some(v.clone()));
            }
            if key == b"C" {
                return Ok(Some(self.1.catalog.clone()));
            }
            if key.starts_with(b"F") {
                return branches::get(self.0, key, self.1.fence);
            }
            Ok(self
                .0
                .prepare_cached("SELECT v FROM records WHERE k=? AND rowid<=?")?
                .query_row((key, self.1.fence), |row| row.get(0))
                .optional()?)
        }

        fn scan(&self, range: Scan<'_>, visit: &mut Visitor<'_>) -> Result<()> {
            scan_overlay(range, &self.1.changes, visit, |visitor| {
                scan_sql(self.0, self.1.fence, range, &mut |k, v| {
                    visitor(k, if k == b"C" { &self.1.catalog } else { v })
                })
            })
        }

        fn put(&mut self, _: &[u8], _: &[u8]) -> Result<()> {
            Err(Error::Invalid("immutable snapshot"))
        }
    }

    #[derive(Clone, Copy, PartialEq, Eq)]
    enum Outer {
        Idle,
        Read,
        Write(i64), // committed fence before the outer transaction's first savepoint
        Failed,
    }

    const APPLICATION: i64 = 0x4d574c44; // MWLD

    impl Sqlite {
        pub fn open(path: &Path, create: bool) -> Result<Self> {
            if create {
                let mut options = fs::OpenOptions::new();
                options.write(true).create_new(true);
                #[cfg(unix)]
                std::os::unix::fs::OpenOptionsExt::mode(&mut options, 0o600);
                #[cfg(windows)]
                std::os::windows::fs::OpenOptionsExt::share_mode(&mut options, 3);
                let file = options.open(path)?;
                return Self::initialize(path, file.metadata()?);
            }
            Self::existing(path, OpenFlags::SQLITE_OPEN_READ_WRITE)
        }

        pub fn open_readonly(path: &Path) -> Result<Self> {
            Self::existing(path, OpenFlags::SQLITE_OPEN_READ_ONLY)
        }

        fn connect(path: &Path, access: OpenFlags) -> Result<Self> {
            let conn = Connection::open_with_flags(
                path,
                access | OpenFlags::SQLITE_OPEN_NO_MUTEX | OpenFlags::SQLITE_OPEN_NOFOLLOW,
            )?;
            conn.busy_timeout(Duration::from_secs(5))?;
            conn.execute_batch("PRAGMA trusted_schema=OFF; PRAGMA foreign_keys=ON;")?;
            Ok(Self {
                conn,
                outer: Outer::Idle,
                workspace: None,
            })
        }

        fn existing(path: &Path, access: OpenFlags) -> Result<Self> {
            let db = Self::connect(path, access)?;
            let app: i64 = db
                .conn
                .query_row("PRAGMA application_id", [], |r| r.get(0))?;
            let version: i64 = db.conn.query_row("PRAGMA user_version", [], |r| r.get(0))?;
            if app != APPLICATION || version != 1 {
                return Err(Error::Invalid("unsupported native database"));
            }
            Ok(db)
        }

        /// Only for an exclusively reserved staging file in a private directory.
        pub fn initialize_empty(path: &Path) -> Result<Self> {
            if !cfg!(any(unix, windows)) {
                return Err(Error::Invalid("cannot verify staging file link count"));
            }
            Self::initialize(path, path.symlink_metadata()?)
        }

        fn initialize(path: &Path, original: fs::Metadata) -> Result<Self> {
            if path.as_os_str() == ":memory:" {
                return Err(Error::Invalid("expected a database file"));
            }
            check_empty(path, &original)?;
            #[cfg(windows)]
            let reserved = reserve_windows(path)?;
            // Do not let SQLite recover a stale journal into the reserved file.
            for suffix in ["-journal", "-wal", "-shm"] {
                let mut name = path.as_os_str().to_owned();
                name.push(suffix);
                match fs::symlink_metadata(name) {
                    Err(e) if e.kind() == std::io::ErrorKind::NotFound => (),
                    Err(e) => return Err(e.into()),
                    Ok(_) => return Err(Error::Invalid("unexpected database sidecar")),
                }
            }
            let mut db = Self::connect(path, OpenFlags::SQLITE_OPEN_READ_WRITE)?;
            // BEGIN EXCLUSIVE can allocate page one in memory even for an empty file.
            let pages: i64 = db.conn.query_row("PRAGMA page_count", [], |r| r.get(0))?;
            if pages != 0 {
                return Err(Error::Invalid("database is not empty"));
            }
            let tx = db
                .conn
                .transaction_with_behavior(TransactionBehavior::Exclusive)?;
            check_empty(path, &original)?;
            #[cfg(windows)]
            check_windows_links(&reserved)?;
            tx.pragma_update(None, "application_id", APPLICATION)?;
            tx.pragma_update(None, "user_version", 1)?;
            tx.execute_batch(
                "CREATE TABLE records(k BLOB NOT NULL PRIMARY KEY, v BLOB NOT NULL);",
            )?;
            tx.commit()?;
            Ok(db)
        }

        fn check_write(&self) -> Result<()> {
            if self.outer == Outer::Read
                || self.workspace.as_ref().is_some_and(|w| !w.writable)
                || self.conn.is_readonly(MAIN_DB)?
            {
                return Err(Error::Invalid("read-only database or transaction"));
            }
            Ok(())
        }

        pub fn workspace(&mut self, write: bool) -> Result<()> {
            if self.outer != Outer::Idle || self.workspace.is_some() {
                return Err(Error::Invalid("command transaction already active"));
            }
            if write {
                self.check_write()?;
            }
            let (catalog, fence) = Workspace::baseline(&self.conn)?;
            self.workspace = Some(Workspace {
                writable: write,
                catalog,
                fence,
                changes: Rows::new(),
            });
            Ok(())
        }

        pub fn begin(&mut self, write: bool) -> Result<()> {
            if self.outer != Outer::Idle || self.workspace.is_some() {
                return Err(Error::Invalid("command transaction already active"));
            }
            if write {
                self.check_write()?;
            }
            let mut tx = self.conn.transaction_with_behavior(behavior(write))?;
            let outer = if write {
                Outer::Write(branches::fence(&tx)?)
            } else {
                // BEGIN DEFERRED alone would not pin a snapshot until the first request.
                tx.query_row("SELECT EXISTS(SELECT 1 FROM records)", [], |_| Ok(()))?;
                Outer::Read
            };
            tx.set_drop_behavior(DropBehavior::Ignore);
            self.outer = outer;
            Ok(())
        }

        pub(crate) fn writing(&self) -> bool {
            self.workspace.as_ref().is_some_and(|w| w.writable)
                || (matches!(self.outer, Outer::Write(_)) && !self.conn.is_autocommit())
        }

        pub fn group(&mut self, action: &str) -> Result<()> {
            self.check_write()?;
            if !matches!(self.outer, Outer::Write(_)) || self.conn.is_autocommit() {
                return Err(Error::Invalid("group needs a write transaction"));
            }
            self.conn.execute_batch(match action {
                "group" => "SAVEPOINT native_group",
                "accept" => "RELEASE native_group",
                "discard" => "ROLLBACK TO native_group; RELEASE native_group",
                _ => return Err(Error::Invalid("invalid transaction group")),
            })?;
            Ok(())
        }

        pub fn end(&mut self, commit: bool) -> Result<()> {
            if let Some(workspace) = self.workspace.take() {
                return if commit {
                    workspace.publish(&mut self.conn)
                } else {
                    Ok(())
                };
            }
            if self.outer == Outer::Idle {
                return Err(Error::Invalid("no command transaction"));
            }
            let result = if !commit {
                Ok(())
            } else if self.outer == Outer::Failed || self.conn.is_autocommit() {
                Err(Error::Invalid("command transaction aborted"))
            } else {
                self.conn.execute_batch("COMMIT").map_err(Error::from)
            };
            // A failed COMMIT (e.g. SQLITE_BUSY) can leave the transaction live.
            if !self.conn.is_autocommit() {
                self.outer = Outer::Failed;
                self.conn.execute_batch("ROLLBACK")?;
            }
            self.outer = Outer::Idle;
            result
        }
    }

    fn check_empty(path: &Path, original: &fs::Metadata) -> Result<()> {
        let current = path.symlink_metadata()?;
        if !current.is_file() || current.len() != 0 || !original.is_file() || original.len() != 0 {
            return Err(Error::Invalid("expected an empty regular file"));
        }
        #[cfg(unix)]
        {
            use std::os::unix::fs::MetadataExt;
            if original.nlink() != 1
                || current.nlink() != 1
                || (original.dev(), original.ino()) != (current.dev(), current.ino())
            {
                return Err(Error::Invalid("linked or replaced staging file"));
            }
        }
        Ok(())
    }

    #[cfg(windows)]
    fn reserve_windows(path: &Path) -> Result<fs::File> {
        use std::os::windows::fs::OpenOptionsExt;
        let file = fs::OpenOptions::new()
            .read(true)
            .share_mode(3) // FILE_SHARE_READ | FILE_SHARE_WRITE, deny rename/delete
            .custom_flags(0x0020_0000) // FILE_FLAG_OPEN_REPARSE_POINT
            .open(path)?;
        check_windows_links(&file)?;
        Ok(file)
    }

    #[cfg(windows)]
    fn check_windows_links(file: &fs::File) -> Result<()> {
        use std::os::windows::io::{AsRawHandle, RawHandle};
        // Stable std does not expose the link count from BY_HANDLE_FILE_INFORMATION.
        #[repr(C)]
        #[derive(Default)]
        struct FileInfo {
            attributes: u32,
            times: [[u32; 2]; 3],
            volume: u32,
            size: [u32; 2],
            links: u32,
            index: [u32; 2],
        }
        #[link(name = "kernel32")]
        unsafe extern "system" {
            fn GetFileInformationByHandle(file: RawHandle, info: *mut FileInfo) -> i32;
        }
        let mut info = FileInfo::default();
        // SAFETY: the borrowed file stays open and info has the Win32 output layout.
        if unsafe { GetFileInformationByHandle(file.as_raw_handle(), &mut info) } == 0 {
            return Err(std::io::Error::last_os_error().into());
        }
        const FILE_ATTRIBUTE_REPARSE_POINT: u32 = 0x400;
        if info.attributes & FILE_ATTRIBUTE_REPARSE_POINT != 0 || info.links != 1 {
            return Err(Error::Invalid("linked staging file"));
        }
        Ok(())
    }

    fn behavior(write: bool) -> TransactionBehavior {
        if write {
            TransactionBehavior::Immediate
        } else {
            TransactionBehavior::Deferred
        }
    }

    // Standalone writes need the fence only on the first F put. Explicit
    // transactions share it across operations, savepoints and group rollbacks.
    struct SqlRows<'a>(&'a Connection, Option<i64>);

    fn scan_sql(
        conn: &Connection,
        fence: i64,
        range: Scan<'_>,
        visit: &mut Visitor<'_>,
    ) -> Result<()> {
        // Every branch still has exactly one key in records. Walk that index
        // in order and seek into history only for heads newer than the fence.
        let history = fence != i64::MAX
            && range.start < b"G".as_slice()
            && range.end > b"F".as_slice()
            && branches::has_history(conn)?;
        let mut stmt = conn.prepare_cached(match (history, range.reverse) {
            (true, false) => {
                "SELECT k,v,rowid FROM records WHERE k>=? AND k<?
                AND (rowid<=? OR (k>=x'46' AND k<x'47')) ORDER BY k"
            }
            (true, true) => {
                "SELECT k,v,rowid FROM records WHERE k>=? AND k<?
                AND (rowid<=? OR (k>=x'46' AND k<x'47')) ORDER BY k DESC"
            }
            (false, false) => "SELECT k,v FROM records WHERE k>=? AND k<? AND rowid<=? ORDER BY k",
            (false, true) => {
                "SELECT k,v FROM records WHERE k>=? AND k<? AND rowid<=? ORDER BY k DESC"
            }
        })?;
        let mut rows = stmt.query((range.start, range.end, fence))?;
        while let Some(row) = rows.next()? {
            let blob = |i| {
                row.get_ref(i)?
                    .as_blob()
                    .map_err(|_| Error::Invalid("non-blob record"))
            };
            let key = blob(0)?;
            let flow = if history && row.get::<_, i64>(2)? > fence {
                let Some(old) = branches::previous(conn, key, fence)? else {
                    continue; // the branch itself was created after the fence
                };
                visit(key, &old)?
            } else {
                visit(key, blob(1)?)?
            };
            if flow.is_break() {
                break;
            }
        }
        Ok(())
    }

    impl Records for SqlRows<'_> {
        fn scan(&self, range: Scan<'_>, visit: &mut Visitor<'_>) -> Result<()> {
            scan_sql(self.0, i64::MAX, range, visit)
        }
        fn get(&self, key: &[u8]) -> Result<Option<Vec<u8>>> {
            Ok(self
                .0
                .prepare_cached("SELECT v FROM records WHERE k=?")?
                .query_row([key], |row| row.get(0))
                .optional()?)
        }
        fn put(&mut self, key: &[u8], bytes: &[u8]) -> Result<()> {
            if key.starts_with(b"F") {
                return branches::put(self.0, &mut self.1, key, bytes);
            }
            // A tag has no history. Reject an accidental replacement at the
            // storage boundary as well as in the catalog's duplicate check.
            let sql = if key.starts_with(b"T") {
                "INSERT INTO records VALUES (?,?)"
            } else {
                "INSERT INTO records VALUES (?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v"
            };
            self.0.prepare_cached(sql)?.execute([key, bytes])?;
            Ok(())
        }
    }

    impl Backend for Sqlite {
        fn transaction<T>(
            &mut self,
            write: bool,
            f: impl FnOnce(&mut dyn Records) -> Result<T>,
        ) -> Result<T> {
            if write {
                self.check_write()?;
            }
            if let Some(workspace) = &mut self.workspace {
                // A failed operation must not contaminate the rest of the request.
                let tx = self.conn.transaction()?;
                let mut edits = Overlay {
                    base: &Snapshot(&tx, workspace),
                    edits: Rows::new(),
                };
                let result = f(&mut edits)?;
                let changes = edits.edits;
                tx.rollback()?;
                if write {
                    workspace.changes.extend(changes);
                }
                return Ok(result);
            }
            let fence = match self.outer {
                Outer::Write(fence) => Some(fence),
                _ => None,
            };
            let run = |conn: &Connection| {
                let mut rows = SqlRows(conn, fence);
                if write {
                    f(&mut rows)
                } else {
                    f(&mut Overlay {
                        base: &rows,
                        edits: Rows::new(),
                    })
                }
            };
            if self.outer == Outer::Idle {
                let tx = self.conn.transaction_with_behavior(behavior(write))?;
                let result = run(&tx)?;
                if write {
                    tx.commit()?;
                } else {
                    tx.rollback()?;
                }
                return Ok(result);
            }
            // SQLite can roll back a whole transaction on I/O errors. Never let a
            // subsequent SAVEPOINT silently start and commit a standalone write.
            if self.outer == Outer::Failed || self.conn.is_autocommit() {
                return Err(Error::Invalid("command transaction aborted"));
            }
            if !write {
                return run(&self.conn);
            }
            let sp = self.conn.savepoint()?;
            let result = run(&sp);
            let cleanup = if result.is_ok() {
                sp.commit()
            } else {
                sp.finish()
            };
            if let Err(e) = cleanup {
                self.outer = Outer::Failed;
                return Err(e.into());
            }
            result
        }
    }

    #[cfg(test)]
    mod branch_tests;

    #[cfg(test)]
    mod tests {
        use super::*;

        #[test]
        fn workspace_reads_are_pinned_without_blocking_a_writer() -> Result<()> {
            let dir = tempfile::tempdir()?;
            let path = dir.path().join("pin.db");
            let mut writer = Sqlite::open(&path, true)?;
            writer.transaction(true, |r| {
                r.put(b"C", b"first")?;
                r.put(b"N0", b"base")
            })?;
            let mut reader = Sqlite::open_readonly(&path)?;
            reader.workspace(false)?;
            assert!(reader.conn.is_autocommit());
            assert!(reader
                .transaction(true, |r| r.put(b"bad", b"edit"))
                .is_err());
            writer.transaction(true, |r| {
                r.put(b"C", b"second")?;
                r.put(b"N1", b"new")?;
                r.put(b"R1", b"receipt")
            })?;
            reader.transaction(false, |r| {
                assert_eq!(r.required(b"C")?, b"first");
                let mut count = 0;
                r.scan(
                    Scan {
                        start: b"N",
                        end: b"O",
                        reverse: false,
                    },
                    &mut |key, value| {
                        assert_eq!((key, value), (b"N0".as_slice(), b"base".as_slice()));
                        count += 1;
                        Ok(ControlFlow::Continue(()))
                    },
                )?;
                assert_eq!(count, 1);
                assert!(r.get(b"N1")?.is_none());
                assert!(r.get(b"R1")?.is_none());
                Ok(())
            })?;
            reader.end(true)?;
            assert_eq!(reader.transaction(false, |r| r.required(b"C"))?, b"second");
            Ok(())
        }

        #[test]
        fn workspace_conflict_never_publishes_partial_changes() -> Result<()> {
            let dir = tempfile::tempdir()?;
            let path = dir.path().join("stage.db");
            let mut a = Sqlite::open(&path, true)?;
            a.transaction(true, |r| r.put(b"C", b"base"))?;
            let mut b = Sqlite::open(&path, false)?;
            for db in [&mut a, &mut b] {
                db.workspace(true)?;
                db.transaction(true, |r| r.put(b"N1", b"node"))?;
                assert!(db.conn.is_autocommit());
                assert!(db.begin(true).is_err());
                assert!(db
                    .transaction::<()>(true, |r| {
                        r.put(b"N1", b"invalid")?;
                        Err(Error::Invalid("fault"))
                    })
                    .is_err());
                assert_eq!(db.transaction(false, |r| r.required(b"N1"))?, b"node");
            }
            a.transaction(true, |r| r.put(b"Ra", b"winner"))?;
            b.transaction(true, |r| r.put(b"Rb", b"loser"))?;
            a.end(true)?;
            assert!(matches!(b.end(true), Err(Error::Conflict(_))));
            assert!(b.conn.is_autocommit());
            b.transaction(false, |r| {
                assert_eq!(r.required(b"Ra")?, b"winner");
                assert_eq!(r.required(b"N1")?, b"node");
                assert!(r.get(b"Rb")?.is_none());
                Ok(())
            })?;
            b.workspace(true)?;
            b.transaction(true, |r| r.put(b"C", b"replacement"))?;
            a.transaction(true, |r| r.put(b"C", b"new catalog"))?;
            assert!(matches!(b.end(true), Err(Error::Conflict(_))));
            assert_eq!(a.transaction(false, |r| r.required(b"C"))?, b"new catalog");
            Ok(())
        }

        #[test]
        fn command_is_atomic_and_failed_writes_are_local() -> Result<()> {
            let dir = tempfile::tempdir()?;
            let path = dir.path().join("test.db");
            let mut db = Sqlite::open(&path, true)?;
            let mut other = Sqlite::open_readonly(&path)?;
            assert!(db.end(true).is_err());
            db.begin(true)?;
            assert!(db.begin(false).is_err());
            db.transaction(true, |r| r.put(b"a", b"first"))?;
            let failure = db.transaction(true, |r| {
                r.put(b"a", b"second")?;
                r.put(b"b", b"discard")?;
                Err::<(), _>(Error::Missing)
            });
            assert!(matches!(failure, Err(Error::Missing)));
            db.transaction(false, |r| {
                assert_eq!(r.required(b"a")?, b"first");
                assert_eq!(r.get(b"b")?, None);
                r.put(b"a", b"preview")?;
                assert_eq!(r.required(b"a")?, b"preview");
                Ok(())
            })?;
            db.transaction(true, |r| r.put(b"c", b"last"))?;
            assert_eq!(other.transaction(false, |r| r.get(b"a"))?, None);
            db.end(true)?;
            assert_eq!(other.transaction(false, |r| r.required(b"a"))?, b"first");
            assert_eq!(other.transaction(false, |r| r.required(b"c"))?, b"last");

            db.begin(true)?;
            db.transaction(true, |r| r.put(b"a", b"changed"))?;
            db.transaction(true, |r| r.put(b"d", b"new"))?;
            db.end(false)?;
            assert_eq!(db.transaction(false, |r| r.required(b"a"))?, b"first");
            assert_eq!(db.transaction(false, |r| r.get(b"d"))?, None);
            Ok(())
        }

        #[test]
        fn read_snapshot_starts_at_begin_and_cannot_upgrade() -> Result<()> {
            let dir = tempfile::tempdir()?;
            let path = dir.path().join("test.db");
            let mut writer = Sqlite::open(&path, true)?;
            writer.conn.execute_batch("PRAGMA journal_mode=WAL")?;
            let mut db = Sqlite::open(&path, false)?;
            let mut ro = Sqlite::open_readonly(&path)?;
            assert!(ro.conn.is_readonly(MAIN_DB)?);
            assert!(ro.begin(true).is_err());
            assert!(ro.transaction::<()>(true, |_| panic!()).is_err());
            db.begin(false)?;
            ro.begin(false)?;
            writer.transaction(true, |r| r.put(b"k", b"published"))?;
            for reader in [&mut db, &mut ro] {
                assert!(reader.begin(true).is_err());
                assert!(reader.transaction::<()>(true, |_| panic!()).is_err());
                reader.transaction(false, |r| {
                    assert_eq!(r.get(b"k")?, None);
                    r.put(b"k", b"temporary")
                })?;
                assert_eq!(reader.transaction(false, |r| r.get(b"k"))?, None);
                reader.end(true)?;
                assert_eq!(
                    reader.transaction(false, |r| r.required(b"k"))?,
                    b"published"
                );
            }
            db.begin(true)?;
            db.end(false)
        }

        #[test]
        fn failed_commit_and_lost_transaction_cannot_leak_writes() -> Result<()> {
            let dir = tempfile::tempdir()?;
            let path = dir.path().join("test.db");
            let mut db = Sqlite::open(&path, true)?;
            db.conn.busy_timeout(Duration::ZERO)?;
            let mut reader = Sqlite::open_readonly(&path)?;
            reader.begin(false)?;
            db.begin(true)?;
            db.transaction(true, |r| r.put(b"k", b"blocked"))?;
            assert!(db.end(true).is_err());
            reader.end(false)?;
            assert_eq!(db.transaction(false, |r| r.get(b"k"))?, None);

            db.begin(true)?;
            db.conn.execute_batch("ROLLBACK")?; // simulate SQLite's automatic rollback
            assert!(db.transaction(true, |r| r.put(b"k", b"escaped")).is_err());
            assert!(db.end(true).is_err());
            assert_eq!(db.transaction(false, |r| r.get(b"k"))?, None);
            Ok(())
        }

        #[test]
        fn initialize_only_reserved_empty_files() -> Result<()> {
            let dir = tempfile::tempdir()?;
            let path = dir.path().join("test.db");
            assert!(Sqlite::initialize_empty(dir.path()).is_err());
            assert!(Sqlite::initialize_empty(&path).is_err());
            assert!(Sqlite::open_readonly(&path).is_err());
            assert!(!path.exists());
            fs::File::create_new(&path)?;
            assert!(Sqlite::open(&path, true).is_err());
            assert!(Sqlite::open_readonly(&path).is_err());
            let journal = dir.path().join("test.db-journal");
            fs::write(&journal, b"untouched")?;
            assert!(Sqlite::initialize_empty(&path).is_err());
            assert_eq!(fs::read(&journal)?, b"untouched");
            fs::remove_file(journal)?;
            let mut db = Sqlite::initialize_empty(&path)?;
            db.transaction(true, |r| r.put(b"key", b"value"))?;
            drop(db);
            let before = fs::read(&path)?;
            assert!(Sqlite::initialize_empty(&path).is_err());
            assert_eq!(fs::read(&path)?, before);
            let mut db = Sqlite::open_readonly(&path)?;
            assert_eq!(db.transaction(false, |r| r.required(b"key"))?, b"value");
            Ok(())
        }

        #[test]
        fn staging_rejects_links() -> Result<()> {
            let dir = tempfile::tempdir()?;
            let path = dir.path().join("test.db");
            fs::File::create_new(&path)?;
            #[cfg(unix)]
            {
                let link = dir.path().join("link");
                std::os::unix::fs::symlink(&path, &link)?;
                assert!(Sqlite::initialize_empty(&link).is_err());
            }
            fs::hard_link(&path, dir.path().join("alias"))?;
            assert!(Sqlite::initialize_empty(&path).is_err());
            assert_eq!(path.metadata()?.len(), 0);
            Ok(())
        }
    }
}
