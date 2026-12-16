//! Process-local BlobDB slots. Only the host shares handles. The underlying
//! Lsm keeps WORLDSTORE exclusively locked through RocksDB shutdown, even for
//! a read-only client (RocksDB itself may need recovery or compaction).
use super::*;
use crate::storage::scan_overlay;
use std::{
    collections::HashMap,
    path::PathBuf,
    sync::{Arc, Condvar, LazyLock, Mutex, Weak},
    time::Duration,
};

// A dead weak entry means an open or the last close is in progress. Wait for
// it without holding up opens or closes of other worlds. Never cache an owner.
static SLOTS: LazyLock<Mutex<HashMap<PathBuf, Weak<Shared>>>> = LazyLock::new(Mutex::default);
static CHANGED: Condvar = Condvar::new();
static HOST_PID: LazyLock<u32> = LazyLock::new(std::process::id);

fn check_process() -> Result<()> {
    if *HOST_PID != std::process::id() {
        return Err(Error::Invalid("cannot inherit BlobDB host across fork"));
    }
    Ok(())
}

struct Registration(PathBuf);

impl Drop for Registration {
    fn drop(&mut self) {
        SLOTS.lock().unwrap().remove(&self.0);
        CHANGED.notify_all();
    }
}

struct Shared {
    store: Lsm,
    writing: Mutex<bool>,
    available: Condvar,
    // Drop last, once RocksDB and its directory lock have both been released.
    _registration: Registration,
}

impl Shared {
    fn open(path: &Path, create: bool) -> Result<Arc<Self>> {
        check_process()?;
        let key = if create {
            let name = path
                .file_name()
                .ok_or(Error::Invalid("expected slot name"))?;
            let parent = path.parent().unwrap();
            if parent.as_os_str().is_empty() {
                std::env::current_dir()?.join(name)
            } else {
                parent.canonicalize()?.join(name)
            }
        } else {
            if !path.symlink_metadata()?.is_dir() {
                return Err(Error::Invalid("expected slot directory"));
            }
            path.canonicalize()?
        };
        let mut slots = SLOTS.lock().unwrap();
        while let Some(entry) = slots.get(&key) {
            if create {
                return Err(Error::Conflict("LSM directory in use"));
            }
            if let Some(shared) = entry.upgrade() {
                drop(slots);
                Lsm::validate(path, &LsmKind::BlobDb.marker())?;
                #[cfg(unix)]
                {
                    use std::os::unix::fs::MetadataExt;
                    let locked = shared.store._lock.metadata()?;
                    let current = path.join("WORLDSTORE").symlink_metadata()?;
                    if (locked.dev(), locked.ino()) != (current.dev(), current.ino()) {
                        return Err(Error::Conflict("LSM directory replaced"));
                    }
                }
                return Ok(shared);
            }
            slots = CHANGED.wait(slots).unwrap();
        }
        slots.insert(key.clone(), Weak::new());
        drop(slots);
        // Failed opens also release the reservation and wake waiters.
        let registration = Registration(key);
        let store = Lsm::open(&registration.0, create, LsmKind::BlobDb)?;
        let shared = Arc::new(Self {
            store,
            writing: Mutex::new(false),
            available: Condvar::new(),
            _registration: registration,
        });
        SLOTS
            .lock()
            .unwrap()
            .insert(shared._registration.0.clone(), Arc::downgrade(&shared));
        CHANGED.notify_all();
        Ok(shared)
    }

    fn rocks(&self) -> &rocksdb::DB {
        let Db::Rocks(db) = &self.store.db else {
            unreachable!()
        };
        db
    }

    // Match SQLite BEGIN IMMEDIATE and its busy timeout. An owned permit can
    // safely survive callbacks and be dropped on another thread by Python GC.
    fn reserve(self: &Arc<Self>) -> Result<Writer> {
        let (mut writing, _) = self
            .available
            .wait_timeout_while(
                self.writing.lock().unwrap(),
                Duration::from_secs(5),
                |busy| *busy,
            )
            .unwrap();
        if *writing {
            return Err(Error::Conflict("BlobDB writer busy"));
        }
        *writing = true;
        Ok(Writer(self.clone()))
    }
}

struct Writer(Arc<Shared>);

impl Drop for Writer {
    fn drop(&mut self) {
        *self.0.writing.lock().unwrap() = false;
        self.0.available.notify_one();
    }
}

mod pinned {
    use super::*;

    // rocksdb 0.25 only provides a borrowed snapshot. Keep the lifetime
    // extension private and expose neither the owner nor a 'static view.
    pub(super) struct Pinned {
        snapshot: rocksdb::Snapshot<'static>,
        _owner: Arc<Shared>,
    }

    impl Pinned {
        pub(super) fn new(owner: &Arc<Shared>) -> Self {
            // SAFETY: the DB is immovable inside this shared Arc allocation.
            // Pinned owns a strong reference, never replaces either field and
            // drops snapshot before _owner. view() borrows only for &self.
            let db = unsafe { &*std::ptr::from_ref(owner.rocks()) };
            Self {
                snapshot: db.snapshot(),
                _owner: owner.clone(),
            }
        }

        pub(super) fn view(&self) -> &rocksdb::Snapshot<'_> {
            &self.snapshot
        }
    }
}

type Undo = Vec<(Vec<u8>, Option<Vec<u8>>)>;

struct Workspace {
    base: pinned::Pinned,
    writable: bool,
    writer: Option<Writer>,
    changes: Rows,
    groups: Vec<Undo>,
}

impl Workspace {
    fn new(shared: &Arc<Shared>, write: bool, optimistic: bool) -> Result<Self> {
        let writer = if write && !optimistic {
            Some(shared.reserve()?)
        } else {
            None
        };
        let base = pinned::Pinned::new(shared);
        if optimistic && base.view().get(b"C")?.is_none() {
            return Err(Error::Missing);
        }
        Ok(Self {
            base,
            writable: write,
            writer,
            changes: Rows::new(),
            groups: Vec::new(),
        })
    }

    fn group(&mut self, action: &str) -> Result<()> {
        if self.writer.is_none() {
            return Err(Error::Invalid("group needs a write transaction"));
        }
        if action == "group" {
            self.groups.push(Vec::new());
            return Ok(());
        }
        let undo = self
            .groups
            .pop()
            .ok_or(Error::Invalid("no transaction group"))?;
        if action == "discard" {
            for (key, old) in undo.into_iter().rev() {
                if let Some(value) = old {
                    self.changes.insert(key, value);
                } else {
                    self.changes.remove(&key);
                }
            }
        } else if let Some(parent) = self.groups.last_mut() {
            parent.extend(undo);
        }
        Ok(())
    }

    fn run<T>(&mut self, write: bool, f: impl FnOnce(&mut dyn Records) -> Result<T>) -> Result<T> {
        // Discard command-local edits on error and for previews.
        let mut command = Overlay {
            base: self,
            edits: Rows::new(),
        };
        let result = f(&mut command)?;
        if write {
            let edits = command.edits;
            if let Some(undo) = self.groups.last_mut() {
                for (key, value) in edits {
                    let old = self.changes.insert(key.clone(), value);
                    undo.push((key, old));
                }
            } else if self.changes.is_empty() {
                self.changes = edits;
            } else {
                self.changes.extend(edits);
            }
        }
        Ok(result)
    }

    fn publish(self, shared: &Arc<Shared>) -> Result<()> {
        if self.changes.is_empty() {
            return Ok(());
        }
        // All writers use the same permit from validation through sync WAL.
        // The sequence covers receipts and blocks even if C never changed.
        let _writer = match self.writer {
            Some(writer) => writer,
            None => shared.reserve()?,
        };
        if self.base.view().sequence_number() != shared.rocks().latest_sequence_number() {
            return Err(Error::Conflict("workspace changed before publication"));
        }
        shared.store.publish(self.changes)
    }
}

impl Records for Workspace {
    fn get(&self, key: &[u8]) -> Result<Option<Vec<u8>>> {
        match self.changes.get(key) {
            Some(value) => Ok(Some(value.clone())),
            None => Ok(self.base.view().get(key)?),
        }
    }

    fn scan(&self, range: Scan<'_>, visit: &mut Visitor<'_>) -> Result<()> {
        scan_overlay(range, &self.changes, visit, |visitor| {
            scan_rocks(range, visitor, self.base.view())
        })
    }

    fn put(&mut self, _: &[u8], _: &[u8]) -> Result<()> {
        Err(Error::Invalid("immutable snapshot"))
    }
}

pub(crate) struct BlobSlot {
    shared: Arc<Shared>,
    readonly: bool,
    outer: Option<Workspace>,
}

impl BlobSlot {
    pub fn open(path: &Path, mode: &str) -> Result<Self> {
        Ok(Self {
            shared: Shared::open(path, mode == "blobdb-create")?,
            readonly: mode == "blobdb-ro",
            outer: None,
        })
    }

    pub fn writing(&self) -> bool {
        self.outer.as_ref().is_some_and(|tx| tx.writable)
    }

    fn check_write(&self) -> Result<()> {
        if self.readonly || self.outer.as_ref().is_some_and(|tx| !tx.writable) {
            return Err(Error::Invalid("read-only database or transaction"));
        }
        Ok(())
    }

    pub fn control(&mut self, action: &str) -> Result<()> {
        check_process()?;
        match action {
            "read" | "write" | "stage" | "snapshot" => {
                if self.outer.is_some() {
                    return Err(Error::Invalid("command transaction already active"));
                }
                let write = matches!(action, "write" | "stage");
                if write {
                    self.check_write()?;
                }
                self.outer = Some(Workspace::new(
                    &self.shared,
                    write,
                    matches!(action, "snapshot" | "stage"),
                )?);
            }
            "group" | "accept" | "discard" => {
                self.check_write()?;
                self.outer
                    .as_mut()
                    .ok_or(Error::Invalid("group needs a write transaction"))?
                    .group(action)?;
            }
            "commit" | "rollback" => {
                let tx = self
                    .outer
                    .take()
                    .ok_or(Error::Invalid("no command transaction"))?;
                if action == "commit" {
                    tx.publish(&self.shared)?;
                }
            }
            _ => return Err(Error::Invalid("invalid transaction operation")),
        }
        Ok(())
    }
}

impl Backend for BlobSlot {
    fn transaction<T>(
        &mut self,
        write: bool,
        f: impl FnOnce(&mut dyn Records) -> Result<T>,
    ) -> Result<T> {
        check_process()?;
        if write {
            self.check_write()?;
        }
        if let Some(tx) = &mut self.outer {
            return tx.run(write, f);
        }
        let mut tx = Workspace::new(&self.shared, write, false)?;
        let result = tx.run(write, f)?;
        tx.publish(&self.shared)?;
        Ok(result)
    }
}
