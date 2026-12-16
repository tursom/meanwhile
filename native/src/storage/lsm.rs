//! Exclusive local stores. BlobDB host handles share one such owner per directory.
use super::{Backend, Overlay, Records, Rows, Scan, Visitor};
use crate::{Error, Result};
use std::{fs, io::Write, path::Path, str::FromStr};

mod host;
pub(crate) use host::BlobSlot;

const BLOB_THRESHOLD: u32 = 4096;
const MEMTABLE: usize = 16 << 20;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum LsmKind {
    RocksDb,
    BlobDb,
    Fjall,
    FjallBlob,
}

impl LsmKind {
    pub const ALL: [Self; 4] = [Self::RocksDb, Self::BlobDb, Self::Fjall, Self::FjallBlob];

    fn marker(self) -> String {
        format!("meanwhile.lsm/1 {}\n", self.name())
    }

    pub fn name(self) -> &'static str {
        match self {
            Self::RocksDb => "rocksdb",
            Self::BlobDb => "blobdb",
            Self::Fjall => "fjall",
            Self::FjallBlob => "fjall-blob",
        }
    }
}

impl FromStr for LsmKind {
    type Err = Error;

    fn from_str(s: &str) -> Result<Self> {
        Self::ALL
            .into_iter()
            .find(|v| v.name() == s)
            .ok_or(Error::Invalid("unknown LSM backend"))
    }
}

enum Db {
    Rocks(rocksdb::DB),
    Fjall(fjall::Keyspace, fjall::Database),
}

pub(crate) struct Lsm {
    db: Db,
    // Released after the DB handles, including on error paths.
    _lock: fs::File,
}

impl Lsm {
    fn validate(path: &Path, format: &str) -> Result<()> {
        let marker = path.join("WORLDSTORE");
        if !path.symlink_metadata()?.is_dir()
            || !marker.symlink_metadata()?.is_file()
            || !path.join("data").symlink_metadata()?.is_dir()
            || fs::read(marker)? != format.as_bytes()
        {
            return Err(Error::Invalid("wrong LSM directory or format"));
        }
        Ok(())
    }

    pub fn open(path: &Path, create: bool, kind: LsmKind) -> Result<Self> {
        let marker = path.join("WORLDSTORE");
        let data = path.join("data");
        let format = kind.marker();
        if create {
            fs::create_dir(path)?;
        } else {
            Self::validate(path, &format)?;
        }
        let mut lock = fs::OpenOptions::new()
            .read(true)
            .write(true)
            .create_new(create)
            .open(&marker)?;
        lock.try_lock()
            .map_err(|_| Error::Conflict("LSM directory in use"))?;
        let db = match kind {
            LsmKind::RocksDb | LsmKind::BlobDb => {
                let mut opts = rocksdb::Options::default();
                opts.create_if_missing(create);
                opts.set_error_if_exists(create);
                opts.set_compression_type(rocksdb::DBCompressionType::None);
                opts.set_write_buffer_size(MEMTABLE);
                if kind == LsmKind::BlobDb {
                    opts.set_enable_blob_files(true);
                    opts.set_min_blob_size(BLOB_THRESHOLD.into());
                    // Historical CAS keys stay live. Aggressive relocation just
                    // rewrites these values during compaction (see BLOB_GC.md).
                    opts.set_enable_blob_gc(false);
                    // The host can open a slot for a single request. Bound the
                    // diagnostic logs independently of the durable write log.
                    opts.set_keep_log_file_num(2);
                    opts.set_log_level(rocksdb::LogLevel::Warn);
                }
                Db::Rocks(rocksdb::DB::open(&opts, &data)?)
            }
            LsmKind::Fjall | LsmKind::FjallBlob => {
                // Database::open and keyspace() can silently create missing data.
                if !create && !data.join("version").symlink_metadata()?.is_file() {
                    return Err(Error::Invalid("missing Fjall version"));
                }
                let db = fjall::Database::builder(&data).open()?;
                if !create && !db.keyspace_exists("records") {
                    return Err(Error::Invalid("missing Fjall records"));
                }
                let records = db.keyspace("records", || {
                    use fjall::config::PartitioningPolicy;

                    // A trivial move can carry an L0 table to an unpinned level
                    // without rewriting it. Partition from L0 so reopened tables
                    // don't require metadata blocks larger than a cache shard.
                    let mut opts = fjall::KeyspaceCreateOptions::default()
                        .max_memtable_size(MEMTABLE as u64)
                        .filter_block_partitioning_policy(PartitioningPolicy::all(true))
                        .index_block_partitioning_policy(PartitioningPolicy::all(true));
                    if kind == LsmKind::FjallBlob {
                        opts = opts.with_kv_separation(Some(
                            fjall::KvSeparationOptions::default()
                                .separation_threshold(BLOB_THRESHOLD),
                        ));
                    }
                    opts
                })?;
                Db::Fjall(records, db)
            }
        };
        if create {
            lock.write_all(format.as_bytes())?;
            lock.sync_all()?;
            #[cfg(unix)]
            fs::File::open(path)?.sync_all()?;
        }
        Ok(Self { db, _lock: lock })
    }

    pub fn flush(&self) -> Result<()> {
        match &self.db {
            Db::Rocks(db) => db.flush()?,
            Db::Fjall(records, _) => records.rotate_memtable_and_wait()?,
        }
        Ok(())
    }

    fn publish(&self, edits: Rows) -> Result<()> {
        match &self.db {
            Db::Rocks(db) => {
                let mut batch = rocksdb::WriteBatch::default();
                for (k, v) in edits {
                    batch.put(k, v);
                }
                let mut opts = rocksdb::WriteOptions::default();
                opts.set_sync(true);
                db.write_opt(batch, &opts)?;
            }
            Db::Fjall(records, db) => {
                let mut batch = db.batch().durability(Some(fjall::PersistMode::SyncAll));
                for (k, v) in edits {
                    batch.insert(records, k, v);
                }
                batch.commit()?;
            }
        }
        Ok(())
    }
}

fn scan_rocks(
    range: Scan<'_>,
    visit: &mut Visitor<'_>,
    snapshot: &rocksdb::Snapshot<'_>,
) -> Result<()> {
    let mut opts = rocksdb::ReadOptions::default();
    opts.set_iterate_range(range.start.to_vec()..range.end.to_vec());
    let mut it = snapshot.raw_iterator_opt(opts);
    if range.reverse {
        it.seek_to_last();
    } else {
        it.seek_to_first();
    }
    while let Some((key, value)) = it.item() {
        if visit(key, value)?.is_break() {
            break;
        }
        if range.reverse {
            it.prev();
        } else {
            it.next();
        }
    }
    it.status()?;
    Ok(())
}

impl Records for Db {
    fn scan(&self, range: Scan<'_>, visit: &mut Visitor<'_>) -> Result<()> {
        match self {
            Self::Rocks(db) => scan_rocks(range, visit, &db.snapshot())?,
            Self::Fjall(records, _) => {
                let mut it = records.range(range.start..range.end);
                while let Some(row) = if range.reverse {
                    it.next_back()
                } else {
                    it.next()
                } {
                    let (k, v) = row.into_inner()?;
                    if visit(&k, &v)?.is_break() {
                        break;
                    }
                }
            }
        }
        Ok(())
    }

    fn get(&self, key: &[u8]) -> Result<Option<Vec<u8>>> {
        Ok(match self {
            Self::Rocks(db) => db.get(key)?,
            Self::Fjall(records, _) => records.get(key)?.map(|v| v.to_vec()),
        })
    }

    fn put(&mut self, _: &[u8], _: &[u8]) -> Result<()> {
        Err(Error::Invalid("expected a write batch"))
    }
}

impl Backend for Lsm {
    fn transaction<T>(
        &mut self,
        write: bool,
        f: impl FnOnce(&mut dyn Records) -> Result<T>,
    ) -> Result<T> {
        let mut tx = Overlay {
            base: &self.db,
            edits: Rows::new(),
        };
        let result = f(&mut tx)?;
        if write && !tx.edits.is_empty() {
            self.publish(tx.edits)?;
        }
        Ok(result)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn fjall_partitions_metadata_from_level_zero_after_reopen() -> Result<()> {
        use fjall::{config::PartitioningPolicy, AbstractTree};

        for kind in [LsmKind::Fjall, LsmKind::FjallBlob] {
            let dir = tempfile::tempdir()?;
            let path = dir.path().join("slot");
            for create in [true, false] {
                let store = Lsm::open(&path, create, kind)?;
                let Db::Fjall(records, _) = &store.db else {
                    panic!("expected Fjall");
                };
                let config = records.tree.tree_config();
                let all = PartitioningPolicy::all(true);
                assert_eq!(config.filter_block_partitioning_policy, all);
                assert_eq!(config.index_block_partitioning_policy, all);
            }
        }
        Ok(())
    }

    #[test]
    fn large_values_are_separated_only_when_requested() -> Result<()> {
        for kind in LsmKind::ALL {
            let dir = tempfile::tempdir()?;
            let path = dir.path().join("slot");
            let mut store = Lsm::open(&path, true, kind)?;
            let value = vec![1; 65536];
            store.transaction(true, |tx| tx.put(b"Btest", &value))?;
            store.flush()?;
            let separated = match &store.db {
                Db::Fjall(records, _) => records.blob_file_count() > 0,
                Db::Rocks(_) => fs::read_dir(path.join("data"))?.any(|f| {
                    f.unwrap()
                        .path()
                        .extension()
                        .is_some_and(|ext| ext == "blob")
                }),
            };
            assert_eq!(
                separated,
                matches!(kind, LsmKind::BlobDb | LsmKind::FjallBlob)
            );
            drop(store);
            let store = Lsm::open(&path, false, kind)?;
            assert_eq!(store.db.required(b"Btest")?, value);
        }
        Ok(())
    }
}
