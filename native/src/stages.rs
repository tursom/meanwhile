//! Benchmark build only. No timing data enters a world, input frame or receipt.
use std::{cell::RefCell, collections::BTreeMap, time::Instant};

thread_local! {
    static SAMPLE: RefCell<(Instant, BTreeMap<&'static str, u64>)> =
        RefCell::new((Instant::now(), BTreeMap::new()));
}

pub fn start() {
    SAMPLE.with_borrow_mut(|(start, _)| *start = Instant::now());
}

pub fn mark(stage: &'static str) {
    SAMPLE.with_borrow_mut(|(start, sample)| {
        sample.insert(stage, start.elapsed().as_nanos() as u64);
        *start = Instant::now();
    });
}

#[pyo3::pyfunction]
pub fn take_stages() -> BTreeMap<&'static str, u64> {
    SAMPLE.with_borrow_mut(|(_, sample)| std::mem::take(sample))
}
