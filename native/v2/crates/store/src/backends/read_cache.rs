//! Only cold snapshot reads enter this cache. Writers intern resolved trees in
//! a separate BlockCache. Eviction drops our Arc, never a reader's reference.
#[cfg(feature = "graph-metrics")]
use super::BlockCache;
use super::{error, Arc, Content, ErrorCode, Hash32, Result};
use hashlink::LinkedHashMap;
use std::any::{Any, TypeId};

const MIB: usize = 1 << 20;

pub(super) fn configured_bytes() -> Result<usize> {
    match std::env::var_os("MEANWHILE_READ_CACHE_MIB") {
        None => Ok(64 * MIB),
        Some(value) => parse_budget(value.to_str()),
    }
}

fn parse_budget(value: Option<&str>) -> Result<usize> {
    value
        .and_then(|s| s.parse::<usize>().ok())
        .and_then(|mib| mib.checked_mul(MIB))
        .ok_or_else(|| error(ErrorCode::SchemaInvalid, "invalid MEANWHILE_READ_CACHE_MIB"))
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

pub(super) struct ReadCache {
    pages: LinkedHashMap<Key, Page>,
    stats: ReadCacheStats,
    #[cfg(feature = "graph-metrics")]
    experiment: Option<BlockCache>,
}

impl ReadCache {
    pub(super) fn new(budget_bytes: usize) -> Self {
        Self {
            pages: LinkedHashMap::new(),
            stats: ReadCacheStats {
                budget_bytes,
                ..Default::default()
            },
            #[cfg(feature = "graph-metrics")]
            experiment: None,
        }
    }

    #[cfg(feature = "graph-metrics")]
    pub(super) fn benchmark(cache: BlockCache) -> Self {
        Self {
            experiment: Some(cache),
            ..Self::new(0)
        }
    }

    pub(super) fn stats(&self) -> Result<ReadCacheStats> {
        #[cfg(feature = "graph-metrics")]
        if self.experiment.is_some() {
            return Err(error(
                ErrorCode::VersionConflict,
                "benchmark cache installed",
            ));
        }
        Ok(ReadCacheStats {
            entries: self.pages.len(),
            ..self.stats
        })
    }

    pub(super) fn get<T: Content>(&mut self, hash: Hash32) -> Option<Arc<T>> {
        #[cfg(feature = "graph-metrics")]
        if let Some(cache) = &mut self.experiment {
            return cache.get(hash);
        }
        let page = self.pages.to_back(&(TypeId::of::<T>(), hash))?;
        self.stats.hits = self.stats.hits.saturating_add(1);
        page.body.clone().downcast().ok()
    }

    pub(super) fn cache<T: Content>(&mut self, hash: Hash32, body: Arc<T>) {
        #[cfg(feature = "graph-metrics")]
        if let Some(cache) = &mut self.experiment {
            return cache.cache(hash, body);
        }
        let s = &mut self.stats;
        s.loads = s.loads.saturating_add(1);
        let budget = s.budget_bytes;
        let charge = charge(&*body);
        if charge > budget {
            s.bypasses = s.bypasses.saturating_add(1);
            return;
        }
        // Lookup and verified load happen under a single lock. Make room
        // before inserting so the linked map can reuse the freed slots.
        while s.estimated_bytes > budget - charge {
            let (_, victim) = self.pages.pop_front().expect("charged page");
            s.estimated_bytes -= victim.charge;
            s.evictions = s.evictions.saturating_add(1);
            #[cfg(feature = "graph-metrics")]
            crate::metrics::detail(|p| p.evictions += 1);
        }
        let old = self
            .pages
            .insert((TypeId::of::<T>(), hash), Page { body, charge });
        s.estimated_bytes += charge;
        debug_assert!(old.is_none());
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use meanwhile_model::Value;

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
