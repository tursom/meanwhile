//! Opt-in counters for single-threaded graph workloads. Exclude KV loads from
//! the HAMT timer. Per-thread counters keep parallel contract tests isolated.
use std::cell::Cell;
use std::time::Instant;

thread_local! {
    static READS: Cell<u64> = const { Cell::new(0) };
    static BYTES: Cell<u64> = const { Cell::new(0) };
    static ROUTING: Cell<u64> = const { Cell::new(0) };
    static WRITES: Cell<u64> = const { Cell::new(0) };
    pub(crate) static TRANSACTIONS: Cell<u64> = const { Cell::new(0) };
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
