//! A transaction observes a single catalog generation. Only the new CAS paths,
//! revision, log entries, receipt and catalog are in its write set. Cached state
//! is private to the handle and discarded on rollback or an external commit.
use super::*;
use crate::blocks::Visitor;
use crate::Hash32;
use serde::{de::DeserializeOwned, Deserialize, Serialize};
use std::collections::BTreeSet;
use std::path::Path;
use std::sync::Mutex;

mod archive;
mod blueprints;
#[cfg(feature = "blobdb")]
mod lsm;
pub mod migration;
mod packing;
#[cfg(feature = "graph-metrics")]
pub mod prototype;
use crate::read_cache::{self, ReadCache, ReadCacheStats};
mod snapshot;
#[cfg(feature = "sqlite")]
mod sqlite;
#[cfg(all(test, any(feature = "sqlite", feature = "blobdb")))]
mod tests;

type Result<T, E = KernelError> = std::result::Result<T, E>;
type Visit<'a> = dyn FnMut(&[u8], &[u8]) -> Result<()> + 'a;
trait Kv {
    fn get(&self, key: &[u8]) -> Result<Option<Vec<u8>>>;
    fn put(&mut self, key: &[u8], value: &[u8]) -> Result<()>;
    fn scan(&self, prefix: &[u8], visit: &mut Visit<'_>) -> Result<()>;
}

enum Db {
    #[cfg(feature = "sqlite")]
    Sqlite(sqlite::Database),
    #[cfg(feature = "blobdb")]
    Blob(lsm::Database),
}
impl Db {
    fn open(uri: &str) -> Result<Self> {
        match uri.split_once(':') {
            #[cfg(feature = "sqlite")]
            Some(("sqlite", path)) if !path.is_empty() => {
                Ok(Self::Sqlite(sqlite::Database::open(Path::new(path))?))
            }
            #[cfg(feature = "blobdb")]
            Some(("blobdb", path)) if !path.is_empty() => {
                Ok(Self::Blob(lsm::Database::open(Path::new(path))?))
            }
            _ => Err(error(ErrorCode::SchemaInvalid, "unsupported store URI")),
        }
    }
    fn transaction<T>(&self, write: bool, run: impl FnOnce(&mut dyn Kv) -> Result<T>) -> Result<T> {
        self.transaction_with_limit(write, None, run)
    }
    fn transaction_with_limit<T>(
        &self,
        write: bool,
        limit: Option<u64>,
        run: impl FnOnce(&mut dyn Kv) -> Result<T>,
    ) -> Result<T> {
        #[cfg(any(test, feature = "graph-metrics"))]
        crate::metrics::TRANSACTIONS.set(crate::metrics::TRANSACTIONS.get() + 1);
        match self {
            #[cfg(feature = "sqlite")]
            Self::Sqlite(db) => db.transaction(write, limit, run),
            #[cfg(feature = "blobdb")]
            Self::Blob(db) => db.transaction(write, limit, run),
            #[cfg(not(any(feature = "sqlite", feature = "blobdb")))]
            _ => {
                let _ = (write, limit, run);
                unreachable!()
            }
        }
    }
}
fn corrupt() -> KernelError {
    error(ErrorCode::StorageCorrupt, "invalid store record")
}
fn encode<T: Serialize>(v: &T) -> Result<Vec<u8>> {
    let bytes = rmp_serde::to_vec(v)
        .map_err(|_| error(ErrorCode::InternalError, "cannot encode store record"))?;
    Ok(packing::pack(bytes))
}
fn decode<T: DeserializeOwned>(v: &[u8]) -> Result<T> {
    rmp_serde::from_slice(&packing::unpack(v)?).map_err(|_| corrupt())
}
fn key(prefix: u8, id: &[u8]) -> Vec<u8> {
    [&[prefix], id].concat()
}
fn next(n: u64) -> Result<u64> {
    n.checked_add(1).ok_or_else(corrupt)
}

// A block serializes just its address. Resolve children before publishing an
// Arc to readers. An invalid address, cycle or missing page fails closed.
struct Reader<'a> {
    kv: &'a dyn Kv,
    cache: &'a mut BlockCache,
    depth: usize,
}
impl Reader<'_> {
    fn read<T: Content>(kv: &dyn Kv, hash: Hash32) -> Result<T> {
        #[cfg(feature = "graph-metrics")]
        let start = std::time::Instant::now();
        let bytes = kv.get(&key(b'b', &hash.0))?.ok_or_else(corrupt)?;
        #[cfg(any(test, feature = "graph-metrics"))]
        crate::metrics::read(bytes.len());
        #[cfg(feature = "graph-metrics")]
        let got = std::time::Instant::now();
        let body: T = decode(&bytes)?;
        #[cfg(feature = "graph-metrics")]
        let decoded = std::time::Instant::now();
        if body.digest() != hash {
            return Err(corrupt());
        }
        #[cfg(feature = "graph-metrics")]
        {
            let verified = std::time::Instant::now();
            crate::metrics::detail(|p| {
                let stats = p.blocks.entry(body.metric_class()).or_default();
                stats.reads += 1;
                stats.bytes += bytes.len() as u64;
                stats.kv_ns += (got - start).as_nanos() as u64;
                stats.decode_ns += (decoded - got).as_nanos() as u64;
                stats.verify_ns += (verified - decoded).as_nanos() as u64;
            });
        }
        Ok(body)
    }
}
impl crate::blocks::Loader for Reader<'_> {
    fn load<T: Content>(&mut self, b: &Block<T>) -> Result<Arc<T>> {
        if let Some(body) = &b.body {
            return Ok(body.clone());
        }
        if let Some(body) = self.cache.get(b.hash()) {
            return Ok(body);
        }
        let body = Arc::new(Self::read::<T>(self.kv, b.hash())?);
        self.cache.cache(b.hash(), body.clone());
        Ok(body)
    }
}
impl Visitor for Reader<'_> {
    type Error = KernelError;
    fn block<T: Content>(&mut self, b: &mut Block<T>) -> Result<()> {
        if b.body.is_some() {
            return Ok(());
        }
        let hash = b.hash();
        if let Some(body) = self.cache.get(hash) {
            b.body = Some(body);
            return Ok(());
        }
        if self.depth >= 80 {
            return Err(corrupt());
        }
        let mut body: T = Self::read(self.kv, hash)?;
        self.depth += 1;
        body.walk(self)?;
        self.depth -= 1;
        let body = Arc::new(body);
        self.cache.cache(hash, body.clone());
        b.body = Some(body);
        Ok(())
    }
}
struct Writer<'a> {
    kv: &'a mut dyn Kv,
    added: BTreeSet<Hash32>,
    strings: Vec<(Hash32, Vec<u8>)>,
}
impl Writer<'_> {
    fn revision(&mut self, root: &Block<Root>, undo_to: Option<Revision>) -> Result<()> {
        let mut data = (**root).clone();
        data.walk(self)?;
        self.kv.put(
            &key(b'r', &data.revision.0.to_be_bytes()),
            &blueprints::encode_row(&data, root.hash(), undo_to)?,
        )
    }
}
impl Visitor for Writer<'_> {
    type Error = KernelError;
    fn block<T: Content>(&mut self, b: &mut Block<T>) -> Result<()> {
        let hash = b.hash();
        let address = key(b'b', &hash.0);
        if b.body.is_none() || self.added.contains(&hash) || self.kv.get(&address)?.is_some() {
            return Ok(());
        }
        let mut body = b.body.as_deref().ok_or_else(corrupt)?.clone();
        body.walk(self)?;
        let data = encode(&body)?;
        self.kv.put(&address, &data)?;
        #[cfg(any(test, feature = "graph-metrics"))]
        crate::metrics::write(data.len());
        #[cfg(feature = "graph-metrics")]
        crate::metrics::detail(|p| {
            let stats = p.blocks.entry(body.metric_class()).or_default();
            stats.writes += 1;
            stats.written += data.len() as u64;
        });
        if (512..=65536).contains(&data.len()) && self.strings.len() < 16 {
            self.strings.push((hash, data));
        }
        self.added.insert(hash);
        Ok(())
    }
}

const CONFIG: &[u8] = b"config/3";
const HEAD: &[u8] = b"head";
#[derive(Serialize, Deserialize)]
struct Catalog {
    generation: u64,
    active: String,
    branches: BTreeMap<String, Revision>,
    tags: BTreeMap<String, Revision>,
    last_seq: u64,
}
#[derive(Default)]
struct Working {
    generation: u64,
    state: State,
    hot: Option<Revision>,
}

impl Record {
    // Revision rows are not CAS blocks. Verify all indexed fields again when
    // loading a cold row, including the undo link outside the root digest.
    fn header(&self, kv: &dyn Kv, rev: Revision) -> Result<Block<Root>> {
        if self.root.body.is_some() {
            return Ok(self.root.clone());
        }
        let bytes = kv
            .get(&key(b'r', &rev.0.to_be_bytes()))?
            .ok_or_else(corrupt)?;
        let (root, hash, undo_to) =
            blueprints::decode_row(&bytes, &self.meta, |_| Ok(self.meta.clone()))?;
        if root.revision != rev
            || root.parent != self.parent
            || undo_to != self.undo_to
            || hash != self.root.hash()
        {
            return Err(corrupt());
        }
        Ok(Block::addressed(root, hash))
    }
}

impl Working {
    fn load(kv: &dyn Kv, initial: &Root, head: Catalog) -> Result<Self> {
        let mut state = State {
            cache: BlockCache::persistent(),
            active: head.active,
            branches: head.branches,
            tags: head.tags,
            ..Default::default()
        };
        let mut locks = BTreeMap::new();
        kv.scan(b"r", &mut |k, v| {
            let (root, hash, undo_to) = blueprints::decode_row(v, &initial.meta, |id| {
                if let std::collections::btree_map::Entry::Vacant(entry) = locks.entry(id) {
                    entry.insert(blueprints::load_lock(kv, id, initial)?);
                }
                Ok(locks[&id].clone())
            })?;
            let rev = root.revision;
            if k != key(b'r', &rev.0.to_be_bytes())
                || (rev.0 == 0 && initial.meta.blueprint.is_some() && hash != initial.digest())
                || (rev.0 == 0) != root.parent.is_none()
                || root
                    .parent
                    .into_iter()
                    .chain(undo_to)
                    .any(|r| !state.history.contains_key(&r))
            {
                return Err(corrupt());
            }
            // Validate every row as before, but only retain genesis (for the
            // pack lock) and the active head, not every cumulative audit map.
            let parent = root.parent;
            let keep = rev == Revision(0) || state.branches.get(&state.active) == Some(&rev);
            state.history.insert(
                rev,
                Record {
                    meta: root.meta.clone(),
                    root: if keep {
                        Block::addressed(root, hash)
                    } else {
                        Block::unresolved(hash)
                    },
                    parent,
                    undo_to,
                },
            );
            Ok(())
        })?;
        if !state.history.contains_key(&Revision(0))
            || !state.branches.contains_key(&state.active)
            || state
                .branches
                .values()
                .chain(state.tags.values())
                .any(|r| !state.history.contains_key(r))
        {
            return Err(corrupt());
        }
        if head.last_seq != 0 {
            let last: OutboxEntry = decode(
                &kv.get(&key(b'o', &head.last_seq.to_be_bytes()))?
                    .ok_or_else(corrupt)?,
            )?;
            if last.outbox_seq != head.last_seq {
                return Err(corrupt());
            }
            state.outbox.push(last);
        }
        Ok(Self {
            hot: state.branches.get(&state.active).copied(),
            state,
            generation: head.generation,
        })
    }
    fn header(&self, kv: &dyn Kv, rev: Revision) -> Result<Block<Root>> {
        self.state
            .history
            .get(&rev)
            .ok_or_else(corrupt)?
            .header(kv, rev)
    }
    fn resolve(
        &mut self,
        kv: &dyn Kv,
        rev: Revision,
        changes: Option<&ScopedChangeSet>,
    ) -> Result<Block<Root>> {
        let mut block = self.header(kv, rev)?;
        if !block.materialized() {
            let data = Arc::make_mut(block.body.as_mut().ok_or_else(corrupt)?);
            let mut reader = Reader {
                kv,
                cache: &mut self.state.cache,
                depth: 0,
            };
            if let Some(changes) = changes {
                data.resolve_changes(changes, &mut reader)?;
            } else {
                data.walk(&mut reader)?;
            }
        }
        Ok(block)
    }
    fn publish(
        &mut self,
        kv: &mut dyn Kv,
        prev: Option<Revision>,
        id: Option<&str>,
        outbox_start: usize,
    ) -> Result<()> {
        let mut writer = Writer {
            kv,
            added: BTreeSet::new(),
            strings: Vec::new(),
        };
        for (_, record) in self.state.history.range((
            prev.map_or(std::ops::Bound::Unbounded, std::ops::Bound::Excluded),
            std::ops::Bound::Unbounded,
        )) {
            writer.revision(&record.root, record.undo_to)?;
        }
        let strings = writer.strings;
        let newest = self.state.history.last_key_value().map(|(r, _)| *r);
        if newest != prev {
            if let Some(old) = self.hot {
                self.evict(old)?;
            }
            self.hot = newest;
        }
        for row in &self.state.outbox[outbox_start..] {
            kv.put(&key(b'o', &row.outbox_seq.to_be_bytes()), &encode(row)?)?;
        }
        if let Some(id) = id {
            let receipt = self.state.receipts.get(id).ok_or_else(corrupt)?;
            kv.put(
                &key(b'q', id.as_bytes()),
                &packing::receipt(encode(receipt)?, &strings),
            )?;
        }
        self.generation = next(self.generation)?;
        kv.put(
            HEAD,
            &encode(&Catalog {
                generation: self.generation,
                active: self.state.active.clone(),
                branches: self.state.branches.clone(),
                tags: self.state.tags.clone(),
                last_seq: self.state.outbox.last().map_or(0, |e| e.outbox_seq),
            })?,
        )
    }
    fn commit(
        &mut self,
        kv: &mut dyn Kv,
        branch: &str,
        expected: Revision,
        changes: ScopedChangeSet,
        receipt: Receipt,
    ) -> Result<Revision> {
        let id = receipt.request_id.clone();
        if let Some(saved) = read_receipt(kv, &id)? {
            return self.state.replay(&saved, &receipt, false);
        }
        self.state.check_head(branch, expected)?;
        let start = self.state.outbox.len();
        let prev = self.state.history.keys().next_back().copied();
        let partial = !self.state.history[&expected]
            .root
            .body
            .as_ref()
            .is_some_and(|root| root.materialized());
        let rev = if partial {
            let base = self.resolve(kv, expected, Some(&changes))?;
            self.state
                .history
                .get_mut(&expected)
                .ok_or_else(corrupt)?
                .root = base;
            // Path loads and sealing may overlap, so use separate partitions
            // under the same byte budget. Neither retains partially loaded trees.
            let mut paths = BlockCache::persistent();
            self.state.commit(
                branch,
                expected,
                changes,
                receipt,
                &mut Reader {
                    kv,
                    cache: &mut paths,
                    depth: 0,
                },
            )?
        } else {
            self.state.commit(
                branch,
                expected,
                changes,
                receipt,
                &mut crate::blocks::Resident,
            )?
        };
        self.publish(kv, prev, Some(&id), start)?;
        if partial {
            let new = &mut self.state.history.get_mut(&rev).ok_or_else(corrupt)?.root;
            let mut header = (**new).clone();
            header.release_pages();
            *new = Block::addressed(header, new.hash());
        }
        self.evict(expected)?;
        self.state.receipts.clear();
        self.state
            .outbox
            .drain(..self.state.outbox.len().saturating_sub(1));
        Ok(rev)
    }
    fn evict(&mut self, rev: Revision) -> Result<()> {
        if rev != Revision(0) {
            self.state
                .history
                .get_mut(&rev)
                .ok_or_else(corrupt)?
                .root
                .body = None;
        }
        Ok(())
    }
}
fn read_receipt(kv: &dyn Kv, id: &str) -> Result<Option<Receipt>> {
    kv.get(&key(b'q', id.as_bytes()))?
        .map(|v| {
            let r: Receipt = packing::read_receipt(kv, &v)?;
            if r.request_id != id {
                return Err(corrupt());
            }
            Ok(r)
        })
        .transpose()
}
struct Shared {
    db: Db,
    pid: u32,
    initial: Root,
    cache: Mutex<Option<Working>>,
    pages: Mutex<ReadCache>,
}
/// Open a SQLite file (`sqlite:/path`) or a BlobDB directory (`blobdb:/path`).
/// The compiled pack lock and bridge configuration must match on every open.
#[derive(Clone)]
pub struct PersistentBackend(Arc<Shared>, Option<u64>);
impl PersistentBackend {
    /// Install a replacement experiment on a fresh benchmark handle only.
    #[cfg(feature = "graph-metrics")]
    pub fn benchmark_policy(
        &mut self,
        policy: Box<dyn crate::cache_trace::Replacement>,
    ) -> Result<()> {
        let shared = Arc::get_mut(&mut self.0).ok_or_else(|| {
            error(
                ErrorCode::VersionConflict,
                "benchmark handle already shared",
            )
        })?;
        shared.pages = Mutex::new(ReadCache::benchmark(BlockCache::measured(policy)));
        Ok(())
    }
    /// Benchmark only. Set the page count per read-cache generation before
    /// sharing the fresh handle. Never change the writer's interning table.
    #[cfg(feature = "graph-metrics")]
    pub fn benchmark_read_cache(&mut self, size: std::num::NonZeroUsize) -> Result<()> {
        let shared = Arc::get_mut(&mut self.0).ok_or_else(|| {
            error(
                ErrorCode::VersionConflict,
                "benchmark handle already shared",
            )
        })?;
        shared.pages = Mutex::new(ReadCache::benchmark(BlockCache::with_generation_size(
            size.get(),
        )));
        Ok(())
    }
    /// Per-call quota. SQLite gets the absolute allowance for its file set.
    /// BlobDB gets the remaining WAL growth allowance after the host charges
    /// existing files and reserves space for flush and compaction. Archive
    /// commands receive the remaining allowance for the compressed file.
    pub fn with_write_limit(&self, bytes: u64) -> Self {
        Self(self.0.clone(), Some(bytes))
    }

    #[cfg(feature = "sqlite")]
    pub fn with_sqlite_limit(&self, bytes: u64) -> Result<Self> {
        match &self.0.db {
            #[cfg(feature = "sqlite")]
            Db::Sqlite(_) => Ok(self.with_write_limit(bytes)),
            #[cfg(feature = "blobdb")]
            Db::Blob(_) => Err(error(ErrorCode::SchemaInvalid, "expected SQLite store")),
        }
    }
    /// Read-cache accounting shared by clones and their pinned snapshots.
    pub fn read_cache_stats(&self) -> Result<ReadCacheStats> {
        self.check_process()?;
        self.0.pages.lock().map_err(poisoned)?.stats()
    }
    /// MEANWHILE_READ_CACHE_MIB is sampled once per open. Defaults to 64.
    pub fn open(uri: &str, packs: &CompiledPackSet, bridges: Vec<BridgeSpec>) -> Result<Self> {
        Self::open_with_read_cache(uri, packs, bridges, read_cache::configured_bytes()?)
    }
    /// The caller supplies the original genesis lock even after a branch has
    /// evolved. A different genesis or an older store format fails closed.
    pub fn open_locked(
        uri: &str,
        packs: &CompiledPackSet,
        bridges: Vec<BridgeSpec>,
        lock: BlueprintLock,
    ) -> Result<Self> {
        Self::open_initial(
            uri,
            Root::locked(packs, bridges, lock)?,
            read_cache::configured_bytes()?,
        )
    }
    /// Override the estimated decoded-byte budget. Zero disables retention.
    pub fn open_with_read_cache(
        uri: &str,
        packs: &CompiledPackSet,
        bridges: Vec<BridgeSpec>,
        bytes: usize,
    ) -> Result<Self> {
        Self::open_initial(uri, Root::initial(packs, bridges), bytes)
    }
    fn open_initial(uri: &str, initial: Root, bytes: usize) -> Result<Self> {
        let db = Db::open(uri)?;
        let (format, config) = blueprints::config(&initial)?;
        let cache = db.transaction(true, |kv| {
            kv.scan(b"config/", &mut |key, _| match key {
                _ if key == format => Ok(()),
                migration::CONFIG_V2 => Err(error(
                    ErrorCode::VersionConflict,
                    "config/2 requires offline adjacency migration",
                )),
                _ => Err(error(ErrorCode::VersionConflict, "unknown store format")),
            })?;
            if let Some(saved) = kv.get(format)? {
                if saved != config {
                    return Err(error(
                        ErrorCode::VersionConflict,
                        "store pack or bridge mismatch",
                    ));
                }
                let head = decode(&kv.get(HEAD)?.ok_or_else(corrupt)?)?;
                return Working::load(kv, &initial, head);
            }
            kv.scan(b"", &mut |_, _| Err(corrupt()))?;
            let mut w = Working::default();
            w.state.cache = BlockCache::persistent();
            w.state.active = "main".into();
            w.state.publish("main", initial.clone(), None);
            kv.put(format, &config)?;
            blueprints::write_lock(kv, &initial.meta)?;
            w.publish(kv, None, None, 0)?;
            Ok(w)
        })?;
        Ok(Self(
            Arc::new(Shared {
                db,
                pid: std::process::id(),
                initial,
                cache: Mutex::new(Some(cache)),
                pages: Mutex::new(if uri.starts_with("blobdb:") {
                    ReadCache::shared_reader(bytes)
                } else {
                    ReadCache::new(bytes)
                }),
            }),
            None,
        ))
    }
    fn check_process(&self) -> Result<()> {
        if self.0.pid != std::process::id() {
            return Err(error(
                ErrorCode::InternalError,
                "store inherited across fork",
            ));
        }
        Ok(())
    }
    fn transaction<T>(
        &self,
        write: bool,
        run: impl FnOnce(&mut Working, &mut dyn Kv) -> Result<T>,
    ) -> Result<T> {
        self.check_process()?;
        let mut cache = self.0.cache.lock().map_err(poisoned)?;
        let result = self.0.db.transaction_with_limit(write, self.1, |kv| {
            let head: Catalog = decode(&kv.get(HEAD)?.ok_or_else(corrupt)?)?;
            if cache
                .as_ref()
                .is_none_or(|w| w.generation != head.generation)
            {
                *cache = Some(Working::load(kv, &self.0.initial, head)?)
            }
            run(cache.as_mut().ok_or_else(corrupt)?, kv)
        });
        if result.is_err() {
            *cache = None
        }
        result
    }
    pub fn read_outbox(&self, after_seq: u64, limit: u32) -> Result<Vec<OutboxEntry>> {
        self.0.db.transaction(false, |kv| {
            let mut rows = Vec::new();
            kv.scan(b"o", &mut |k, v| {
                if rows.len() < limit as usize && k > &key(b'o', &after_seq.to_be_bytes())[..] {
                    rows.push(decode(v)?)
                }
                Ok(())
            })?;
            Ok(rows)
        })
    }
    pub fn block_count(&self) -> Result<usize> {
        self.0.db.transaction(false, |kv| {
            let mut count = 0;
            for prefix in [b"r", b"b"] {
                kv.scan(prefix, &mut |_, _| {
                    count += 1;
                    Ok(())
                })?;
            }
            Ok(count)
        })
    }
}
impl WorldStore for PersistentBackend {
    fn undo_target(&self, branch: &str, expected: Revision) -> Result<Revision> {
        self.transaction(false, |w, _| w.state.undo_target(branch, expected))
    }
    fn evolve(&self, change: BlueprintChange<'_>) -> Result<Revision> {
        self.transaction(!change.preview, |w, kv| w.evolve(kv, change))
    }
    fn open_snapshot(&self, branch: &str, at: Option<Revision>) -> Result<Box<dyn Snapshot>> {
        self.check_process()?;
        let pin = |root: Block<Root>| -> Box<dyn Snapshot> {
            if root.materialized() {
                Box::new(root)
            } else {
                Box::new(snapshot::ColdSnapshot {
                    store: self.clone(),
                    root,
                })
            }
        };
        // Branch ancestry is append-only, so a positive historical lookup
        // cannot be invalidated by another writer.
        if at.is_some() {
            let cache = self.0.cache.lock().map_err(poisoned)?;
            if let Some(w) = cache.as_ref() {
                if let Ok(rev) = w.state.resolve(branch, at) {
                    let root = &w.state.history[&rev].root;
                    if root.body.is_some() {
                        return Ok(pin(root.clone()));
                    }
                }
            }
        }
        self.transaction(false, |w, kv| {
            let rev = w.state.resolve(branch, at)?;
            Ok(pin(w.header(kv, rev)?))
        })
    }
    fn get_receipt(&self, id: &str) -> Result<Option<Receipt>> {
        self.0.db.transaction(false, |kv| read_receipt(kv, id))
    }
    fn commit(
        &self,
        branch: &str,
        expected: Revision,
        changes: ScopedChangeSet,
        receipt: Receipt,
    ) -> Result<Revision> {
        self.transaction(true, |w, kv| {
            w.commit(kv, branch, expected, changes, receipt)
        })
    }
    fn manage(&self, cmd: ManageCommand) -> Result<Value> {
        use ManageCommand::*;
        match cmd {
            Archive { archive_path } => archive::archive(self, &archive_path),
            Restore {
                archive_path,
                target_uri,
            } => archive::restore(self, &archive_path, &target_uri),
            Copy {
                branch,
                at,
                target_uri,
            } => archive::copy(self, &branch, at, &target_uri),
            cmd => {
                let write = !matches!(cmd, ListBranches | Timeline { .. } | Diff { .. });
                self.transaction(write, |w, kv| {
                    let prev = w.state.history.keys().next_back().copied();
                    let value = w.state.manage(cmd, |rev, record| record.header(kv, rev))?;
                    if write {
                        w.publish(kv, prev, None, w.state.outbox.len())?
                    }
                    Ok(value)
                })
            }
        }
    }
}
