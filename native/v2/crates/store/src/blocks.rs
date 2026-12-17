//! The writer interns sealed blocks. Readers follow direct Arc links, including
//! after the store has been dropped. Only dirty paths are hashed at publication.
use crate::{AdjEntry, BridgeSpec, DeliveryRecord};
use meanwhile_model::{
    CompBitset, CompTypeId, Edge, EdgeId, EntityId, Generation, Hash32, Node, NodeId, Revision,
    ScopeId, Seq, Value,
};
use sha2::{Digest, Sha256};
use std::any::{Any, TypeId};
use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::ops::Deref;
use std::sync::Arc;

#[derive(Default)]
pub(crate) struct BlockCache(HashMap<(TypeId, Hash32), Arc<dyn Any + Send + Sync>>);

impl BlockCache {
    pub fn len(&self) -> usize {
        self.0.len()
    }
}

/// Fixed-width integers, length-delimited sequences, ordered maps and child
/// addresses. Never hash a pointer, randomized map, or a Debug representation.
pub(crate) trait Content: Clone + Send + Sync + 'static {
    fn encode(&self, h: &mut Sha256);
    fn seal(&mut self, _cache: &mut BlockCache) {}
    fn digest(&self) -> Hash32 {
        let mut h = Sha256::new();
        self.encode(&mut h);
        Hash32(h.finalize().into())
    }
}

#[derive(Clone, Default)]
pub(crate) struct Block<T> {
    hash: Option<Hash32>,
    body: Arc<T>,
}

impl<T> Deref for Block<T> {
    type Target = T;
    fn deref(&self) -> &T {
        &self.body
    }
}

impl<T: Content> Block<T> {
    pub fn new(body: T) -> Self {
        Self {
            hash: None,
            body: Arc::new(body),
        }
    }
    pub fn edit(&mut self) -> &mut T {
        self.hash = None;
        Arc::make_mut(&mut self.body)
    }
    pub fn hash(&self) -> Hash32 {
        self.hash.expect("published blocks are sealed")
    }
}

impl<T: Content> Content for Block<T> {
    fn encode(&self, h: &mut Sha256) {
        self.hash().encode(h);
    }
    fn seal(&mut self, cache: &mut BlockCache) {
        if self.hash.is_some() {
            return;
        }
        Arc::make_mut(&mut self.body).seal(cache);
        let hash = self.body.digest();
        let cached = cache
            .0
            .entry((TypeId::of::<T>(), hash))
            .or_insert_with(|| self.body.clone());
        self.body = cached
            .clone()
            .downcast()
            .expect("cache keyed by block type");
        self.hash = Some(hash);
    }
}

macro_rules! integers {
    ($($t:ty),*) => {$(impl Content for $t {
        fn encode(&self, h: &mut Sha256) { h.update(self.to_be_bytes()); }
    })*};
}
integers!(u8, u32, u64);

macro_rules! fields {
    ($t:ty, $($field:tt),+) => {
        impl Content for $t {
            fn encode(&self, h: &mut Sha256) {
                h.update(concat!(stringify!($t), "\0"));
                $(self.$field.encode(h);)+
            }
        }
    };
}
fields!(NodeId, 0);
fields!(EdgeId, 0);
fields!(ScopeId, 0);
fields!(Generation, 0);
fields!(Revision, 0);
fields!(Seq, 0);
fields!(CompTypeId, 0);
fields!(CompBitset, lo, hi);
fields!(Node, id, generation, components);
fields!(Edge, id, src, dst, generation, components);
fields!(AdjEntry, edge_id, peer, generation, comp_bitset);
fields!(
    DeliveryRecord,
    delivery_id,
    target_scope,
    channel,
    at_rev,
    at_seq,
    payload,
    provenance_occ_id
);
fields!(
    BridgeSpec,
    id,
    from_scope,
    to_scope,
    channel,
    allowed_fields
);

impl Content for Hash32 {
    fn encode(&self, h: &mut Sha256) {
        h.update(self.0);
    }
}
impl Content for EntityId {
    fn encode(&self, h: &mut Sha256) {
        match self {
            Self::Node(id) => id.encode(h),
            Self::Edge(id) => id.encode(h),
        }
    }
}
impl Content for String {
    fn encode(&self, h: &mut Sha256) {
        (self.len() as u64).encode(h);
        h.update(self.as_bytes());
    }
}
impl Content for Value {
    fn encode(&self, h: &mut Sha256) {
        let bytes = self.canonical_bytes();
        (bytes.len() as u64).encode(h);
        h.update(bytes);
    }
}
impl<A: Content, B: Content> Content for (A, B) {
    fn encode(&self, h: &mut Sha256) {
        self.0.encode(h);
        self.1.encode(h);
    }
}
impl Content for (String, u32, Hash32) {
    fn encode(&self, h: &mut Sha256) {
        self.0.encode(h);
        self.1.encode(h);
        self.2.encode(h);
    }
}
impl<T: Content> Content for Vec<T> {
    fn encode(&self, h: &mut Sha256) {
        (self.len() as u64).encode(h);
        for v in self {
            v.encode(h);
        }
    }
}
impl Content for BTreeSet<String> {
    fn encode(&self, h: &mut Sha256) {
        (self.len() as u64).encode(h);
        for v in self {
            v.encode(h);
        }
    }
}
impl<K: Content, V: Content> Content for BTreeMap<K, V> {
    fn encode(&self, h: &mut Sha256) {
        (self.len() as u64).encode(h);
        for (k, v) in self {
            k.encode(h);
            v.encode(h);
        }
    }
    fn seal(&mut self, cache: &mut BlockCache) {
        for child in self.values_mut() {
            child.seal(cache);
        }
    }
}

// The first 64 slots are embedded in the scope root. Each level consumes six
// independent bits. Full route collisions remain distinguishable by exact key.
const LEAF_SIZE: usize = 64;
#[derive(Clone)]
pub(crate) struct Hamt<K, V> {
    slots: BTreeMap<u8, Block<Shard<K, V>>>,
    len: usize,
}
#[derive(Clone)]
enum Shard<K, V> {
    Leaf(BTreeMap<K, V>),
    Branch(Hamt<K, V>),
}
impl<K, V> Default for Hamt<K, V> {
    fn default() -> Self {
        Self {
            slots: BTreeMap::new(),
            len: 0,
        }
    }
}
impl<K: Content + Ord, V: Content> Hamt<K, V> {
    pub fn is_empty(&self) -> bool {
        self.len == 0
    }
    pub fn leaves<'a>(&'a self, output: &mut Vec<std::collections::btree_map::Iter<'a, K, V>>) {
        for shard in self.slots.values() {
            match &**shard {
                Shard::Leaf(entries) => output.push(entries.iter()),
                Shard::Branch(children) => children.leaves(output),
            }
        }
    }
    pub fn get(&self, key: &K) -> Option<&V> {
        let mut map = self;
        for byte in key.digest().0 {
            match &**map.slots.get(&(byte & 63))? {
                Shard::Leaf(entries) => return entries.get(key),
                Shard::Branch(next) => map = next,
            }
        }
        None
    }
    pub fn insert(&mut self, key: K, value: V) -> Option<V> {
        let route = key.digest();
        self.change(key, Some(value), &route.0)
    }
    pub fn entry(&mut self, key: &K) -> &mut V
    where
        V: Default,
    {
        if self.get(key).is_none() {
            self.insert(key.clone(), V::default());
        }
        let mut map = self;
        for byte in key.digest().0 {
            match map.slots.get_mut(&(byte & 63)).unwrap().edit() {
                Shard::Leaf(entries) => return entries.get_mut(key).unwrap(),
                Shard::Branch(next) => map = next,
            }
        }
        unreachable!("every route ends at a leaf")
    }
    pub fn remove(&mut self, key: &K) -> Option<V> {
        self.change(key.clone(), None, &key.digest().0)
    }
    fn change(&mut self, key: K, value: Option<V>, route: &[u8]) -> Option<V> {
        let slot = route[0] & 63;
        let putting = value.is_some();
        let shard = if putting {
            self.slots
                .entry(slot)
                .or_insert_with(|| Block::new(Shard::Leaf(BTreeMap::new())))
        } else {
            self.slots.get_mut(&slot)?
        }
        .edit();
        let old = match shard {
            Shard::Leaf(entries) => {
                let old = match value {
                    Some(v) => entries.insert(key, v),
                    None => entries.remove(&key),
                };
                if entries.len() > LEAF_SIZE && route.len() > 1 {
                    let mut branch = Self::default();
                    for (k, v) in std::mem::take(entries) {
                        let path = k.digest();
                        let next = path.0.len() - route.len() + 1;
                        branch.change(k, Some(v), &path.0[next..]);
                    }
                    *shard = Shard::Branch(branch);
                } else if entries.is_empty() {
                    self.slots.remove(&slot);
                }
                old
            }
            Shard::Branch(branch) => {
                let old = branch.change(key, value, &route[1..]);
                if branch.len <= LEAF_SIZE {
                    let mut leaf = BTreeMap::new();
                    for child in branch.slots.values() {
                        let Shard::Leaf(entries) = &**child else {
                            unreachable!("small branches collapse bottom-up")
                        };
                        leaf.extend(entries.clone());
                    }
                    *shard = Shard::Leaf(leaf);
                }
                old
            }
        };
        if putting && old.is_none() {
            self.len += 1;
        }
        if !putting && old.is_some() {
            self.len -= 1;
        }
        old
    }
}
impl<K: Content, V: Content> Content for Hamt<K, V> {
    fn encode(&self, h: &mut Sha256) {
        self.slots.encode(h);
    }
    fn seal(&mut self, cache: &mut BlockCache) {
        self.slots.seal(cache);
    }
}
impl<K: Content, V: Content> Content for Shard<K, V> {
    fn encode(&self, h: &mut Sha256) {
        match self {
            Self::Leaf(entries) => {
                h.update(b"leaf");
                entries.encode(h);
            }
            Self::Branch(branch) => {
                h.update(b"branch");
                branch.encode(h);
            }
        }
    }
    fn seal(&mut self, cache: &mut BlockCache) {
        match self {
            Self::Leaf(entries) => entries.seal(cache),
            Self::Branch(branch) => branch.seal(cache),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn equal_content_is_interned_and_editing_detaches_the_arc() {
        let mut cache = BlockCache::default();
        let mut a = Block::new(Value::Int(5));
        let mut b = Block::new(Value::Int(5));
        a.seal(&mut cache);
        b.seal(&mut cache);
        assert!(Arc::ptr_eq(&a.body, &b.body));
        *b.edit() = Value::Int(6);
        b.seal(&mut cache);
        assert_eq!(*a, Value::Int(5));
        assert_ne!(a.hash(), b.hash());
        assert_eq!(cache.len(), 2);
    }

    #[test]
    fn exhausted_hash_route_preserves_exact_keys_and_collapses_after_delete() {
        #[derive(Clone, Eq, PartialEq, Ord, PartialOrd)]
        struct Collision(u32);
        impl Content for Collision {
            fn encode(&self, h: &mut Sha256) {
                self.0.encode(h);
            }
            fn digest(&self) -> Hash32 {
                Hash32([0; 32])
            }
        }
        let mut trie = Hamt::default();
        for i in 0..=64 {
            trie.insert(Collision(i), i);
        }
        let mut cache = BlockCache::default();
        trie.seal(&mut cache);
        let pinned = trie.clone();
        assert_eq!(trie.remove(&Collision(1)), Some(1));
        trie.seal(&mut cache);
        assert!(matches!(*trie.slots[&0], Shard::Leaf(_)));
        assert_ne!(trie.digest(), pinned.digest());
        assert_eq!(trie.get(&Collision(1)), None);
        for i in 0..=64 {
            assert_eq!(pinned.get(&Collision(i)), Some(&i));
        }
    }
}
