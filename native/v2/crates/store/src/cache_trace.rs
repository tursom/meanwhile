//! Feature-gated logical page trace for synthetic benchmarks. Intern keys on
//! this thread only. No CAS addresses or application values escape the trace.
use crate::{blocks::Content, Hash32};
use std::{any::TypeId, cell::RefCell, collections::HashMap, time::Instant};

pub const PATH_START: u32 = 1 << 31;
pub type Key = (TypeId, Hash32);

/// Read-cache experiment only. Can request eviction, never supply block data.
pub trait Replacement: Send + Sync {
    fn hit(&mut self, key: Key, evict: &mut dyn FnMut(Key));
    fn admit(
        &mut self,
        key: Key,
        class: &'static str,
        items: usize,
        evict: &mut dyn FnMut(Key),
    ) -> bool;
}
#[derive(Default)]
pub struct Trace {
    pub blocks: Vec<Page>,
    pub accesses: Vec<u32>,
    keys: HashMap<(TypeId, Hash32), u32>,
    first: bool,
}
pub struct Page {
    pub class: &'static str,
    pub items: usize,
    pub encoded: u64,
    pub load_ns: u64,
}
thread_local! { static TRACE:RefCell<Option<Trace>>=const {RefCell::new(None)}; }

/// Start on a newly opened persistent handle, before its first snapshot read.
pub fn capture<T>(f: impl FnOnce() -> T) -> (T, Trace) {
    struct Reset;
    impl Drop for Reset {
        fn drop(&mut self) {
            TRACE.set(None);
        }
    }
    TRACE.with_borrow_mut(|s| {
        assert!(s.is_none());
        *s = Some(Trace::default());
    });
    let _reset = Reset;
    let value = f();
    let mut trace = TRACE.take().unwrap();
    trace.keys = HashMap::new();
    (value, trace)
}

pub fn position() -> usize {
    TRACE.with_borrow(|s| s.as_ref().unwrap().accesses.len())
}

pub(crate) fn begin_path() -> usize {
    TRACE.with_borrow_mut(|s| {
        s.as_mut().map_or(0, |t| {
            t.first = true;
            t.accesses.len()
        })
    })
}
// The real reader retries a missing path in a transaction. Remove its probe
// prefix so each simulated cache can generate its own retries independently.
pub(crate) fn retry(mark: usize) {
    TRACE.with_borrow_mut(|s| {
        if let Some(t) = s {
            t.accesses.truncate(mark);
            t.first = true;
        }
    });
}

pub(crate) fn begin_load() -> Option<(Instant, u64)> {
    TRACE.with_borrow(|s| {
        s.as_ref()
            .map(|_| (Instant::now(), crate::graph_metrics().1))
    })
}

pub(crate) fn access<T: Content>(hash: Hash32, body: &T, start: Option<(Instant, u64)>) {
    TRACE.with_borrow_mut(|s| {
        let Some(t) = s else { return };
        let id = *t.keys.entry((TypeId::of::<T>(), hash)).or_insert_with(|| {
            let (time, bytes) = start.expect("cache must be empty at trace start");
            let id = u32::try_from(t.blocks.len()).unwrap();
            assert!(id < PATH_START);
            t.blocks.push(Page {
                load_ns: time.elapsed().as_nanos() as u64,
                encoded: crate::graph_metrics().1 - bytes,
                class: body.metric_class(),
                items: body.metric_items(),
            });
            id
        });
        t.accesses.push(if std::mem::take(&mut t.first) {
            id | PATH_START
        } else {
            id
        });
    });
}
