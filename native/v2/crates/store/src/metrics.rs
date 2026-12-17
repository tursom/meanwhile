//! Opt-in counters for single-threaded graph workloads. Exclude KV loads from
//! the HAMT timer. Per-thread counters keep parallel contract tests isolated.
use std::cell::Cell;
use std::time::Instant;
#[cfg(feature = "graph-metrics")]
use std::{cell::RefCell, collections::BTreeMap};

thread_local! {
    #[cfg(feature = "graph-metrics")]
    static DETAIL: RefCell<Option<GraphProfile>> = const { RefCell::new(None) };
    static READS: Cell<u64> = const { Cell::new(0) };
    static BYTES: Cell<u64> = const { Cell::new(0) };
    static ROUTING: Cell<u64> = const { Cell::new(0) };
    static WRITES: Cell<u64> = const { Cell::new(0) };
    pub(crate) static TRANSACTIONS: Cell<u64> = const { Cell::new(0) };
}

#[cfg(feature = "graph-metrics")]
#[derive(Default)]
pub struct BlockStats {
    pub reads: u64,
    pub bytes: u64,
    pub kv_ns: u64,
    pub decode_ns: u64,
    pub verify_ns: u64,
    pub writes: u64,
    pub written: u64,
}

/// Per-thread detail for the scale benchmark. Shard leaves include entity
/// payloads, so keep them separate from routing-only internal branches.
#[cfg(feature = "graph-metrics")]
#[derive(Default)]
pub struct GraphProfile {
    pub blocks: BTreeMap<&'static str, BlockStats>,
    pub key_sha_ns: u64,
    pub cache_hits: u64,
    pub evictions: u64,
    pub transactions: u64,
}

/// Capture one operation, restoring any enclosing profile even on unwind.
#[cfg(feature = "graph-metrics")]
pub fn graph_profile<T>(f: impl FnOnce() -> T) -> (T, GraphProfile) {
    struct Reset(Option<GraphProfile>);
    impl Drop for Reset {
        fn drop(&mut self) {
            DETAIL.set(self.0.take());
        }
    }
    let _reset = Reset(DETAIL.replace(Some(GraphProfile::default())));
    let tx = TRANSACTIONS.get();
    let output = f();
    let mut p = DETAIL.take().unwrap();
    p.transactions = TRANSACTIONS.get() - tx;
    (output, p)
}

#[cfg(feature = "graph-metrics")]
pub fn patch_bytes(patch: &crate::PatchOp) -> Result<usize, rmp_serde::encode::Error> {
    rmp_serde::to_vec(patch).map(|v| v.len())
}

#[cfg(feature = "graph-metrics")]
pub(crate) fn detail(f: impl FnOnce(&mut GraphProfile)) {
    DETAIL.with_borrow_mut(|p| {
        if let Some(p) = p {
            f(p)
        }
    });
}

#[cfg(feature = "graph-metrics")]
pub(crate) fn key_digest<K: crate::blocks::Content>(key: &K) -> crate::Hash32 {
    if !DETAIL.with_borrow(Option::is_some) {
        return key.digest();
    }
    let start = Instant::now();
    let hash = key.digest();
    let ns = start.elapsed().as_nanos() as u64;
    detail(|p| p.key_sha_ns += ns);
    hash
}

/// Cumulative CAS reads, encoded bytes read, HAMT lookup ns and encoded CAS
/// bytes written on the calling thread. Catalog and receipt I/O are excluded.
pub fn graph_metrics() -> (u64, u64, u64, u64) {
    (READS.get(), BYTES.get(), ROUTING.get(), WRITES.get())
}

pub(crate) fn read(bytes: usize) {
    READS.set(READS.get() + 1);
    BYTES.set(BYTES.get() + bytes as u64);
}

pub(crate) fn write(bytes: usize) {
    WRITES.set(WRITES.get() + bytes as u64);
}

pub(crate) struct Lookup(Instant);
impl Lookup {
    pub fn start() -> Self {
        Self(Instant::now())
    }
    pub fn exclude<T>(&mut self, run: impl FnOnce() -> T) -> T {
        let start = Instant::now();
        let result = run();
        self.0 += start.elapsed();
        result
    }
}
impl Drop for Lookup {
    fn drop(&mut self) {
        ROUTING.set(ROUTING.get() + self.0.elapsed().as_nanos() as u64);
    }
}
