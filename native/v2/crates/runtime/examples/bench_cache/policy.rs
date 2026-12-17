//! Offline replacement simulation. Dense integer IDs index the trace, so the
//! timed loop excludes DB access, key hashing, object allocation and locking.
use std::collections::VecDeque;

const NONE: u32 = u32::MAX;
const GENS: usize = 8;
#[derive(Clone, Copy, PartialEq, Debug)]
pub(super) enum Policy {
    Dual,
    Lru,
    Clock,
    Multi,
}
impl Policy {
    // Conservative logical charges, not the process size of the simulator.
    pub fn overhead(self) -> usize {
        96 + match self {
            Self::Dual => 0,
            Self::Lru => 8,
            Self::Clock => 8,
            Self::Multi => 16,
        }
    }
}
#[derive(Clone, Copy)]
struct Entry {
    linked: bool,
    prev: u32,
    next: u32,
    age: u64,
}
const FREE: Entry = Entry {
    linked: false,
    prev: NONE,
    next: NONE,
    age: 0,
};

pub(super) struct Cache {
    kind: Policy,
    limit: usize,
    weights: Vec<usize>,
    removed: Option<Vec<u32>>,
    slots: Vec<Entry>,
    queues: [VecDeque<u32>; GENS],
    head: u32,
    tail: u32,
    oldest: u64,
    young: u64,
    admitted: usize,
    pub used: usize,
    pub count: usize,
    pub peak: usize,
    pub peak_count: usize,
    pub evictions: u64,
    pub inspected: u64,
}
impl Cache {
    pub fn new(kind: Policy, limit: usize, weights: &[usize]) -> Self {
        Self {
            kind,
            limit,
            weights: weights.to_vec(),
            removed: None,
            slots: vec![FREE; weights.len()],
            queues: Default::default(),
            head: NONE,
            tail: NONE,
            oldest: 0,
            young: 0,
            admitted: 0,
            used: 0,
            count: 0,
            peak: 0,
            peak_count: 0,
            evictions: 0,
            inspected: 0,
        }
    }
    fn unlink(&mut self, id: u32) {
        let e = self.slots[id as usize];
        if e.prev == NONE {
            self.head = e.next;
        } else {
            self.slots[e.prev as usize].next = e.next;
        }
        if e.next == NONE {
            self.tail = e.prev;
        } else {
            self.slots[e.next as usize].prev = e.prev;
        }
    }
    fn append(&mut self, id: u32) {
        if self.tail == NONE {
            self.head = id;
        } else {
            self.slots[self.tail as usize].next = id;
        }
        self.slots[id as usize].prev = self.tail;
        self.slots[id as usize].next = NONE;
        self.tail = id;
    }
    fn remove(&mut self, id: u32) {
        debug_assert!(self.slots[id as usize].linked);
        self.slots[id as usize] = FREE;
        if let Some(removed) = &mut self.removed {
            removed.push(id);
        }
        self.evictions += 1;
        self.used -= self.weights[id as usize];
        self.count -= 1;
    }
    // Like BlockCache, remove a warm hit before rotating. A promoted ID can
    // still have a stale queue entry, identified by the generation number.
    fn promote(&mut self, id: u32) {
        let size = self.weights[id as usize];
        if self.admitted + size > self.limit / 2 {
            self.young += 1;
            self.admitted = 0;
            let q = self.young as usize % 2;
            while let Some(old) = self.queues[q].pop_front() {
                self.inspected += 1;
                if old != id && self.slots[old as usize].age + 2 == self.young {
                    self.remove(old);
                }
            }
        }
        self.admitted += size;
        self.slots[id as usize].age = self.young;
        self.queues[self.young as usize % 2].push_back(id);
    }
    pub fn touch(&mut self, id: u32) -> bool {
        let e = &mut self.slots[id as usize];
        if !e.linked {
            return false;
        }
        match self.kind {
            Policy::Dual => {
                if e.age != self.young {
                    self.promote(id)
                }
            }
            Policy::Lru => {
                if id != self.tail {
                    self.unlink(id);
                    self.append(id)
                }
            }
            Policy::Clock => e.age = 1,
            Policy::Multi => e.age = self.young,
        }
        true
    }
    fn evict(&mut self) {
        let id = match self.kind {
            Policy::Dual => unreachable!(),
            Policy::Lru => {
                self.inspected += 1;
                let id = self.head;
                self.unlink(id);
                id
            }
            Policy::Clock => loop {
                self.inspected += 1;
                let id = self.queues[0].pop_front().unwrap();
                let e = &mut self.slots[id as usize];
                if e.age == 0 {
                    break id;
                }
                e.age = 0;
                self.queues[0].push_back(id);
            },
            Policy::Multi => loop {
                self.inspected += 1;
                while self.queues[self.oldest as usize % GENS].is_empty() {
                    self.oldest += 1;
                }
                let id = self.queues[self.oldest as usize % GENS]
                    .pop_front()
                    .unwrap();
                let age = self.slots[id as usize].age;
                if age == self.oldest {
                    break id;
                }
                self.queues[age as usize % GENS].push_back(id);
            },
        };
        self.remove(id);
    }
    pub fn insert(&mut self, id: u32) {
        let size = self.weights[id as usize];
        debug_assert!(!self.slots[id as usize].linked);
        if size > self.limit || (self.kind == Policy::Dual && size > self.limit / 2) {
            return;
        }
        if self.kind == Policy::Dual {
            self.promote(id);
        } else {
            while self.used + size > self.limit {
                self.evict();
            }
            match self.kind {
                Policy::Lru => self.append(id),
                Policy::Clock => {
                    self.queues[0].push_back(id);
                    self.slots[id as usize].age = 1;
                }
                Policy::Multi => {
                    // Advance with admitted bytes. No hard per-generation quota.
                    while self.oldest < self.young
                        && self.queues[self.oldest as usize % GENS].is_empty()
                    {
                        self.oldest += 1;
                    }
                    if self.admitted + size > self.limit / GENS
                        && self.young - self.oldest + 1 < GENS as u64
                    {
                        self.young += 1;
                        self.admitted = 0;
                    }
                    self.admitted += size;
                    self.slots[id as usize].age = self.young;
                    self.queues[self.young as usize % GENS].push_back(id);
                }
                Policy::Dual => unreachable!(),
            }
        }
        self.slots[id as usize].linked = true;
        self.used += size;
        self.count += 1;
        self.peak = self.peak.max(self.used);
        self.peak_count = self.peak_count.max(self.count);
        assert!(self.used <= self.limit);
    }
}

use meanwhile_store::cache_trace::{Key, Replacement};
use std::collections::HashMap;

// The live benchmark uses exactly the same replacement state machine as
// replay. Recycle IDs on eviction so metadata stays bounded by the high water
// mark. The store owns the Arc bodies and performs all validation and reads.
pub(super) struct Live {
    cache: Cache,
    shapes: HashMap<String, Vec<usize>>,
    ids: HashMap<Key, u32>,
    keys: Vec<Key>,
    free: Vec<u32>,
}
impl Live {
    pub fn new(kind: Policy, limit: usize, shapes: HashMap<String, Vec<usize>>) -> Self {
        let mut cache = Cache::new(kind, limit, &[]);
        cache.removed = Some(vec![]);
        Self {
            cache,
            shapes,
            ids: HashMap::new(),
            keys: vec![],
            free: vec![],
        }
    }
    fn flush(&mut self, evict: &mut dyn FnMut(Key)) {
        for id in self.cache.removed.as_mut().unwrap().drain(..) {
            let key = self.keys[id as usize];
            assert_eq!(self.ids.remove(&key), Some(id));
            evict(key);
            self.free.push(id);
        }
    }
}
impl Replacement for Live {
    fn hit(&mut self, key: Key, evict: &mut dyn FnMut(Key)) {
        assert!(self.cache.touch(self.ids[&key]));
        self.flush(evict);
    }
    fn admit(
        &mut self,
        key: Key,
        class: &'static str,
        items: usize,
        evict: &mut dyn FnMut(Key),
    ) -> bool {
        let bytes = self.shapes[class][items];
        assert!(bytes > 0, "missing calibration {class} {items}");
        let size = bytes + self.cache.kind.overhead();
        let id = if let Some(id) = self.free.pop() {
            self.keys[id as usize] = key;
            self.cache.weights[id as usize] = size;
            id
        } else {
            let id = u32::try_from(self.keys.len()).unwrap();
            self.keys.push(key);
            self.cache.weights.push(size);
            self.cache.slots.push(FREE);
            id
        };
        self.cache.insert(id);
        self.flush(evict);
        if !self.cache.slots[id as usize].linked {
            self.free.push(id);
            return false;
        }
        assert!(self.ids.insert(key, id).is_none());
        true
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn lru_retains_the_newest_and_clock_gives_a_second_chance() {
        for policy in [Policy::Lru, Policy::Clock] {
            let mut c = Cache::new(policy, 3, &[1; 5]);
            for id in 0..3 {
                c.insert(id);
            }
            assert!(c.touch(0));
            c.insert(3);
            assert_eq!(c.touch(0), policy == Policy::Lru);
            assert_eq!(c.touch(1), policy == Policy::Clock);
            assert!(c.touch(2));
            c.insert(4);
            assert!(c.touch(2));
        }
    }
    #[test]
    fn multi_promotes_lazily_and_evicts_one_old_page() {
        let mut c = Cache::new(Policy::Multi, 8, &[1; 9]);
        for id in 0..8 {
            c.insert(id);
        }
        assert!(c.touch(0));
        c.insert(8);
        assert!(c.touch(0));
        assert!(!c.touch(1));
        assert_eq!(c.evictions, 1);
    }
    #[test]
    fn mixed_sizes_conserve_bytes_and_count() {
        let weights: Vec<_> = (1..=137).collect();
        for policy in [Policy::Dual, Policy::Lru, Policy::Clock, Policy::Multi] {
            let mut c = Cache::new(policy, 240, &weights);
            for i in 0..2000u32 {
                let id = (i * i + 19 * i) % 137;
                if !c.touch(id) {
                    c.insert(id);
                }
                let active = c.slots.iter().zip(&weights).filter(|(e, _)| e.linked);
                assert_eq!(active.clone().count(), c.count);
                assert_eq!(active.map(|(_, b)| b).sum::<usize>(), c.used);
            }
        }
    }
}
