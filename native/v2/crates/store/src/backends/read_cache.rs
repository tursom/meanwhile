//! Independent byte pools for cold reads and writer interning. Share capacity,
//! never page identities, between stores. Eviction only drops the cache's Arc.
#[cfg(feature = "graph-metrics")]
use crate::blocks::BlockCache;
use crate::blocks::Content;
use hashlink::LinkedHashMap;
use meanwhile_model::{ErrorCode, Hash32, KernelError};
use std::any::{Any, TypeId};
use std::sync::{Arc, LazyLock, Mutex};

type Result<T> = std::result::Result<T, KernelError>;

const MIB: usize = 1 << 20;

pub(crate) fn configured_bytes() -> Result<usize> {
    match std::env::var_os("MEANWHILE_READ_CACHE_MIB") {
        None => Ok(64 * MIB),
        Some(value) => parse_budget(value.to_str()),
    }
}

fn parse_budget(value: Option<&str>) -> Result<usize> {
    value
        .and_then(|s| s.parse::<usize>().ok())
        .and_then(|mib| mib.checked_mul(MIB))
        .ok_or_else(|| {
            KernelError::new(ErrorCode::SchemaInvalid, "invalid MEANWHILE_READ_CACHE_MIB")
        })
}

/// Per-open cache totals. Hits include successful probes before a transaction
/// retry. Loads count verified pages, including pages too large to keep.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct ReadCacheStats {
    pub budget_bytes: usize,
    pub estimated_bytes: usize,
    pub entries: usize,
    pub hits: u64,
    pub loads: u64,
    pub evictions: u64,
    pub bypasses: u64,
}

type Key = (TypeId, Hash32);
struct Page {
    body: Arc<dyn Any + Send + Sync>,
    charge: usize,
}

// Linked node, hash table slot and Arc counters in addition to the payload.
fn charge<T: Content>(body: &T) -> usize {
    let overhead = size_of::<Key>() + size_of::<Page>() + 6 * size_of::<usize>();
    (overhead + size_of::<T>()).saturating_add(body.heap_bytes())
}

#[derive(Default)]
struct Partition {
    pages: LinkedHashMap<Key, Page>,
    stats: ReadCacheStats,
}

impl Partition {
    fn evict(&mut self) -> usize {
        let (_, victim) = self.pages.pop_front().expect("charged page");
        self.stats.estimated_bytes -= victim.charge;
        self.stats.evictions = self.stats.evictions.saturating_add(1);
        #[cfg(feature = "graph-metrics")]
        crate::metrics::detail(|p| p.evictions += 1);
        victim.charge
    }
}

// Evict from the least recently used nonempty handle, oldest page first.
// Neither database I/O nor hashing/decoding runs under the pool lock.
struct Pool {
    budget: usize,
    used: usize,
    next: u64,
    handles: LinkedHashMap<u64, Partition>,
}

impl Pool {
    fn new(budget: usize) -> Arc<Mutex<Self>> {
        Arc::new(Mutex::new(Self {
            budget,
            used: 0,
            next: 0,
            handles: LinkedHashMap::new(),
        }))
    }
}

static READERS: LazyLock<Arc<Mutex<Pool>>> = LazyLock::new(|| Pool::new(128 * MIB));
static WRITERS: LazyLock<Arc<Mutex<Pool>>> = LazyLock::new(|| Pool::new(16 * MIB));

pub(crate) struct ReadCache {
    pool: Arc<Mutex<Pool>>,
    id: u64,
    pid: u32,
    #[cfg(feature = "graph-metrics")]
    experiment: Option<BlockCache>,
}

impl Drop for ReadCache {
    fn drop(&mut self) {
        if self.pid == std::process::id() {
            let mut pool = self.pool.lock().unwrap_or_else(|e| e.into_inner());
            if let Some(handle) = pool.handles.remove(&self.id) {
                pool.used -= handle.stats.estimated_bytes;
                drop(pool);
                drop(handle);
            }
        }
    }
}

impl ReadCache {
    pub(crate) fn new(bytes: usize) -> Self {
        Self::join(Pool::new(bytes), bytes)
    }

    pub(crate) fn shared_reader(bytes: usize) -> Self {
        Self::join(READERS.clone(), bytes)
    }

    pub(crate) fn shared_writer() -> Self {
        Self::join(WRITERS.clone(), 16 * MIB)
    }

    fn join(pool: Arc<Mutex<Pool>>, bytes: usize) -> Self {
        let mut p = pool.lock().unwrap_or_else(|e| e.into_inner());
        let id = p.next;
        p.next += 1;
        let mut handle = Partition::default();
        handle.stats.budget_bytes = bytes.min(p.budget);
        p.handles.insert(id, handle);
        drop(p);
        Self {
            pool,
            id,
            pid: std::process::id(),
            #[cfg(feature = "graph-metrics")]
            experiment: None,
        }
    }

    #[cfg(feature = "graph-metrics")]
    pub(super) fn benchmark(cache: BlockCache) -> Self {
        let mut reader = Self::new(0);
        reader.experiment = Some(cache);
        reader
    }

    pub(super) fn stats(&self) -> Result<ReadCacheStats> {
        #[cfg(feature = "graph-metrics")]
        if self.experiment.is_some() {
            return Err(KernelError::new(
                ErrorCode::VersionConflict,
                "benchmark cache installed",
            ));
        }
        let pool = self.pool.lock().unwrap_or_else(|e| e.into_inner());
        let handle = &pool.handles[&self.id];
        Ok(ReadCacheStats {
            entries: handle.pages.len(),
            ..handle.stats
        })
    }

    pub(super) fn get<T: Content>(&mut self, hash: Hash32) -> Option<Arc<T>> {
        #[cfg(feature = "graph-metrics")]
        if let Some(cache) = &mut self.experiment {
            return cache.get(hash);
        }
        let mut pool = self.pool.lock().unwrap_or_else(|e| e.into_inner());
        let handle = pool.handles.to_back(&self.id)?;
        let page = handle.pages.to_back(&(TypeId::of::<T>(), hash))?;
        handle.stats.hits = handle.stats.hits.saturating_add(1);
        page.body.clone().downcast().ok()
    }

    pub(super) fn cache<T: Content>(&mut self, hash: Hash32, body: Arc<T>) {
        #[cfg(feature = "graph-metrics")]
        if let Some(cache) = &mut self.experiment {
            return cache.cache(hash, body);
        }
        let charge = charge(&*body);
        let mut pool = self.pool.lock().unwrap_or_else(|e| e.into_inner());
        let handle = pool.handles.to_back(&self.id).expect("registered cache");
        let s = &mut handle.stats;
        s.loads = s.loads.saturating_add(1);
        let budget = s.budget_bytes;
        if charge > budget {
            s.bypasses = s.bypasses.saturating_add(1);
            return;
        }
        let mut freed = 0;
        while handle.stats.estimated_bytes > budget - charge {
            freed += handle.evict();
        }
        pool.used -= freed;
        while pool.used > pool.budget - charge {
            let victim = pool
                .handles
                .values_mut()
                .find(|h| !h.pages.is_empty())
                .expect("charged handle");
            pool.used -= victim.evict();
        }
        let handle = pool.handles.get_mut(&self.id).expect("registered cache");
        let old = handle
            .pages
            .insert((TypeId::of::<T>(), hash), Page { body, charge });
        handle.stats.estimated_bytes += charge;
        pool.used += charge;
        debug_assert!(old.is_none());
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use meanwhile_model::Value;

    #[test]
    fn pool_shares_capacity_but_not_contents_and_releases_closed_handles() {
        let unit = charge(&1u64);
        let pool = Pool::new(unit * 2);
        let mut a = ReadCache::join(pool.clone(), unit * 4);
        let mut b = ReadCache::join(pool.clone(), unit);
        let k = Hash32([1; 32]);
        a.cache(k, Arc::new(1u64));
        assert!(b.get::<u64>(k).is_none());
        b.cache(k, Arc::new(2u64));
        let pinned = b.get::<u64>(k).unwrap();
        assert_eq!(*a.get::<u64>(k).unwrap(), 1);
        a.cache(Hash32([2; 32]), Arc::new(3u64));
        assert_eq!(b.stats().unwrap().evictions, 1);
        assert_eq!(a.stats().unwrap().budget_bytes, 2 * unit);
        assert_eq!(*pinned, 2);
        assert_eq!(pool.lock().unwrap().used, 2 * unit);
        drop(a);
        assert_eq!(pool.lock().unwrap().used, 0);
        b.cache(k, Arc::new(4u64));
        b.cache(Hash32([3; 32]), Arc::new(5u64));
        assert_eq!(b.stats().unwrap().entries, 1);
        drop(b);
        assert!(pool.lock().unwrap().handles.is_empty());
    }

    #[test]
    fn budget_is_checked_in_mib() {
        assert_eq!(parse_budget(Some("0")).unwrap(), 0);
        assert_eq!(parse_budget(Some("256")).unwrap(), 256 << 20);
        for invalid in [
            None,
            Some(""),
            Some("-1"),
            Some("64M"),
            Some(&usize::MAX.to_string()),
        ] {
            assert!(parse_budget(invalid).is_err());
        }
    }

    #[test]
    fn hit_promotes_only_matching_type_and_eviction_preserves_external_arcs() {
        let key = Hash32([1; 32]);
        let other = Hash32([2; 32]);
        let bytes = charge(&0u64);
        let mut c = ReadCache::new(2 * bytes);
        c.cache(key, Arc::new(1u64));
        let pinned = Arc::new(2u32);
        c.cache(key, pinned.clone());
        assert_eq!(*c.get::<u64>(key).unwrap(), 1);
        c.cache(other, Arc::new(3u64));
        assert!(c.get::<u32>(key).is_none());
        assert_eq!(Arc::strong_count(&pinned), 1);
        assert_eq!(*c.get::<u64>(key).unwrap(), 1);
        assert_eq!(*c.get::<u64>(other).unwrap(), 3);
        let s = c.stats().unwrap();
        assert_eq!((s.hits, s.loads, s.evictions, s.entries), (3, 3, 1, 2));
        assert_eq!(s.estimated_bytes, s.budget_bytes);
    }

    #[test]
    fn nested_payload_can_evict_multiple_pages_or_bypass_without_pollution() {
        let big =
            Value::Map([("k".into(), Value::List(vec![Value::Str("x".repeat(4096))]))].into());
        let bytes = charge(&big);
        assert!(bytes > 4096);
        let mut c = ReadCache::new(bytes);
        for i in 0..3 {
            c.cache(Hash32([i; 32]), Arc::new(i));
        }
        let k = Hash32([3; 32]);
        c.cache(k, Arc::new(big.clone()));
        c.cache(Hash32([4; 32]), Arc::new("y".repeat(bytes)));
        assert_eq!(*c.get::<Value>(k).unwrap(), big);
        let s = c.stats().unwrap();
        assert_eq!(
            (s.entries, s.estimated_bytes, s.evictions, s.bypasses),
            (1, bytes, 3, 1)
        );
    }
}
