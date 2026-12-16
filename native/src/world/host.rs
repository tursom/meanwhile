//! File ownership and multi-command transactions for local CLI/HTTP hosts.
use super::*;

#[cfg(all(test, feature = "lsm"))]
mod blob_tests;

#[cfg(any(feature = "sqlite", feature = "lsm"))]
impl Engine {
    /// BlobDB host handles share a process-exclusive directory owner. `blobdb-create`
    /// requires an absent path. `blobdb-ro` is a logical read-only handle on the
    /// same recoverable database as `blobdb-rw`. Direct Engine::lsm stays exclusive.
    pub fn open_slot(path: &std::path::Path, mode: &str) -> Result<Self> {
        #[cfg(feature = "sqlite")]
        use crate::storage::sqlite::Sqlite;
        let backend = match mode {
            #[cfg(feature = "lsm")]
            "blobdb-create" | "blobdb-ro" | "blobdb-rw" => {
                Store::BlobSlot(Box::new(crate::storage::lsm::BlobSlot::open(path, mode)?))
            }
            #[cfg(feature = "sqlite")]
            "ro" => Store::Sqlite(Sqlite::open_readonly(path)?),
            #[cfg(feature = "sqlite")]
            "rw" => Store::Sqlite(Sqlite::open(path, false)?),
            #[cfg(feature = "sqlite")]
            "empty" => Store::Sqlite(Sqlite::initialize_empty(path)?),
            _ => return Err(Error::Invalid("invalid slot mode")),
        };
        Ok(Self {
            backend,
            plans: PlanCache::default(),
        })
    }

    pub fn transaction(&mut self, action: &str) -> Result<()> {
        match &mut self.backend {
            #[cfg(feature = "lsm")]
            Store::BlobSlot(db) => db.control(action),
            #[cfg(feature = "sqlite")]
            Store::Sqlite(db) => match action {
                "snapshot" => db.workspace(false),
                "stage" => db.workspace(true),
                "read" => db.begin(false),
                "write" => db.begin(true),
                "commit" => db.end(true),
                "rollback" => db.end(false),
                "group" | "accept" | "discard" => db.group(action),
                _ => Err(Error::Invalid("invalid transaction operation")),
            },
            _ => Err(Error::Invalid("expected a file-backed slot")),
        }
    }
}

impl Engine {
    /// Copy only the requested lineage. A copy gets a fresh identity, no replay
    /// privileges and no unrelated branches; sparse original IDs are stable.
    pub fn copy_lineage(
        &mut self,
        source: &mut Self,
        head: u64,
        identity: String,
    ) -> Result<Value> {
        name(&identity)?;
        source.backend.run(false, |src| {
            let original: Catalog = serde_json::from_value(decode(META, &src.required(CATALOG)?)?)?;
            if identity == original.save_id {
                return Err(Error::Conflict("duplicate save identity"));
            }
            self.backend.run(true, |dst| {
                fresh(dst)?;
                let mut copy = Catalog {
                    save_id: identity,
                    active: "main".into(),
                    active_revision: 0,
                    branches: BTreeMap::from([("main".into(), Position { head, revision: 0 })]),
                    tags: BTreeMap::new(),
                    preferences: original.preferences.clone(),
                    next: increment(head)?,
                    node_count: Some(0),
                };
                let mut cursor = Some(head);
                let mut expected = None;
                while let Some(id) = cursor {
                    let mut rec = original.node(src, id)?;
                    if expected.is_some_and(|n| n != rec.step)
                        || rec.parent.is_some_and(|p| p >= id)
                        || rec.parent.is_none() != (id == 0 && rec.step == 0)
                    {
                        return Err(Error::Invalid("invalid source lineage"));
                    }
                    cursor = rec.parent;
                    expected = rec.step.checked_sub(1);
                    if cursor.is_some() && expected.is_none() {
                        return Err(Error::Invalid("invalid source step"));
                    }
                    rec.state = blocks::store(dst, blocks::read(src, &rec.state, &[])?)?;
                    rec.private = blocks::store(dst, blocks::read(src, &rec.private, &[])?)?;
                    rec.summary = blocks::single(dst, &blocks::read(src, &rec.summary, &[])?)?;
                    copy.insert(dst, id, rec)?;
                }
                publish(dst, &copy)
            })
        })
    }
}
