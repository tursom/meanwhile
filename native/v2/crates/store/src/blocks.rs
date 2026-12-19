//! The writer interns sealed blocks. Readers follow direct Arc links, including
//! after the store has been dropped. Only dirty paths are hashed at publication.
use crate::{AdjEntry, BridgeSpec, DeliveryRecord};
use meanwhile_model::{
    CompBitset, CompTypeId, Edge, EdgeId, EntityId, Generation, Hash32, Node, NodeId, Revision,
    ScopeId, Seq, Value,
};
use serde::{de::DeserializeOwned, Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::any::{Any, TypeId};
use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::ops::Deref;
use std::sync::Arc;

type GenerationMap = HashMap<(TypeId, Hash32), Arc<dyn Any + Send + Sync>>;
#[derive(Default)]
pub(crate) struct BlockCache {
    hot: GenerationMap,
    warm: GenerationMap,
    limit: Option<usize>,
    bytes: Option<Box<crate::read_cache::ReadCache>>,
    #[cfg(feature = "graph-metrics")]
    policy: Option<Box<dyn crate::cache_trace::Replacement>>,
}

impl BlockCache {
    pub fn persistent() -> Self {
        Self {
            bytes: Some(Box::new(crate::read_cache::ReadCache::shared_writer())),
            ..Self::default()
        }
    }
    #[cfg(feature = "graph-metrics")]
    pub fn measured(policy: Box<dyn crate::cache_trace::Replacement>) -> Self {
        Self {
            policy: Some(policy),
            ..Self::default()
        }
    }
    pub fn len(&self) -> usize {
        self.hot.len() + self.warm.len()
    }
    // The old two-generation policy is retained for benchmark comparisons.
    #[cfg(feature = "graph-metrics")]
    pub fn bounded() -> Self {
        Self::with_generation_size(2048)
    }
    #[cfg(feature = "graph-metrics")]
    pub fn with_generation_size(limit: usize) -> Self {
        Self {
            limit: Some(limit),
            ..Default::default()
        }
    }
    fn rotate(&mut self) {
        if self.limit.is_some_and(|n| self.hot.len() >= n) {
            #[cfg(feature = "graph-metrics")]
            crate::metrics::detail(|p| p.evictions += self.warm.len() as u64);
            self.warm.clear();
            std::mem::swap(&mut self.hot, &mut self.warm);
        }
    }
    pub fn get<T: Content>(&mut self, hash: Hash32) -> Option<Arc<T>> {
        if let Some(cache) = &mut self.bytes {
            return cache.get(hash);
        }
        let key = (TypeId::of::<T>(), hash);
        #[cfg(feature = "graph-metrics")]
        if let Some(policy) = &mut self.policy {
            let body = self.hot.get(&key)?.clone();
            policy.hit(key, &mut |victim| {
                self.hot.remove(&victim);
            });
            return body.downcast().ok();
        }
        if let Some(body) = self.hot.get(&key) {
            return body.clone().downcast().ok();
        }
        let body = self.warm.remove(&key)?.downcast::<T>().ok()?;
        self.cache(hash, body.clone());
        Some(body)
    }
    pub fn cache<T: Content>(&mut self, hash: Hash32, body: Arc<T>) {
        if let Some(cache) = &mut self.bytes {
            // A resolved parent can retain an entire graph through child Arcs.
            // Only intern self-contained leaves in the persistent writer pool.
            if !body.has_links() {
                cache.cache(hash, body);
            }
            return;
        }
        #[cfg(feature = "graph-metrics")]
        if let Some(policy) = &mut self.policy {
            if !policy.admit(
                (TypeId::of::<T>(), hash),
                body.metric_class(),
                body.metric_items(),
                &mut |victim| {
                    self.hot.remove(&victim);
                },
            ) {
                return;
            }
        }
        self.rotate();
        self.hot.insert((TypeId::of::<T>(), hash), body);
    }
}

pub(crate) trait Loader {
    const RESIDENT: bool = false;
    fn load<T: Content>(&mut self, block: &Block<T>) -> Result<Arc<T>, crate::KernelError>;
}

pub(crate) struct Resident;
impl Loader for Resident {
    const RESIDENT: bool = true;
    fn load<T: Content>(&mut self, block: &Block<T>) -> Result<Arc<T>, crate::KernelError> {
        block.body.clone().ok_or_else(|| {
            crate::KernelError::new(
                meanwhile_model::ErrorCode::StorageCorrupt,
                "missing resident block",
            )
        })
    }
}

// Sealing, persisting and resolving addresses must visit exactly the same links.
pub(crate) trait Visitor {
    type Error;
    fn block<T: Content>(&mut self, block: &mut Block<T>) -> Result<(), Self::Error>;
}

// Keep mutable traversal and read-only copying on the same set of child links.
macro_rules! links {
    ($($field:tt),+) => {
        fn has_links(&self) -> bool { true }
        fn heap_bytes(&self) -> usize {
            0 $(+ self.$field.heap_bytes())+
        }
        fn walk<W: $crate::blocks::Visitor>(&mut self, visitor: &mut W) -> Result<(), W::Error> {
            $(self.$field.walk(visitor)?;)+
            Ok(())
        }
        fn share(&self, cache: &mut $crate::blocks::BlockCache) {
            $(self.$field.share(cache);)+
        }
    };
}
pub(crate) use links;

/// Fixed-width integers, length-delimited sequences, ordered maps and child
/// addresses. Never hash a pointer, randomized map, or a Debug representation.
pub(crate) trait Content:
    Clone + Send + Sync + Serialize + DeserializeOwned + 'static
{
    fn has_links(&self) -> bool {
        false
    }
    /// Estimated heap storage owned by a decoded value, excluding its inline
    /// size. A decoded Block contains only an address, never its child page.
    fn heap_bytes(&self) -> usize {
        0
    }
    #[cfg(feature = "graph-metrics")]
    fn metric_class(&self) -> &'static str {
        "other"
    }
    #[cfg(feature = "graph-metrics")]
    fn metric_items(&self) -> usize {
        0
    }
    fn encode(&self, h: &mut Sha256);
    fn walk<W: Visitor>(&mut self, _visitor: &mut W) -> Result<(), W::Error> {
        Ok(())
    }
    fn share(&self, _cache: &mut BlockCache) {}
    fn seal(&mut self, cache: &mut BlockCache) {
        let Ok(()) = self.walk(cache);
    }
    fn digest(&self) -> Hash32 {
        let mut h = Sha256::new();
        self.encode(&mut h);
        Hash32(h.finalize().into())
    }
}

#[derive(Clone)]
pub(crate) struct Block<T> {
    hash: Option<Hash32>,
    pub(crate) body: Option<Arc<T>>,
}
impl<T> Serialize for Block<T> {
    fn serialize<S: serde::Serializer>(&self, s: S) -> Result<S::Ok, S::Error> {
        s.serialize_bytes(
            &self
                .hash
                .ok_or_else(|| serde::ser::Error::custom("unsealed block"))?
                .0,
        )
    }
}
impl<'de, T> Deserialize<'de> for Block<T> {
    fn deserialize<D: serde::Deserializer<'de>>(d: D) -> Result<Self, D::Error> {
        let bytes = <&[u8]>::deserialize(d)?;
        let hash = Hash32(
            bytes
                .try_into()
                .map_err(|_| serde::de::Error::custom("bad block address"))?,
        );
        Ok(Self {
            hash: Some(hash),
            body: None,
        })
    }
}
impl<T: Content + Default> Default for Block<T> {
    fn default() -> Self {
        Self::new(T::default())
    }
}

impl<T> Deref for Block<T> {
    type Target = T;
    fn deref(&self) -> &T {
        self.body.as_deref().expect("resolved block")
    }
}

impl<T: Content> Block<T> {
    /// Hydration only attaches immutable content. Unlike edit(), it keeps the
    /// published address valid while descending into a child on a cold path.
    pub fn hydrate(&mut self, loader: &mut impl Loader) -> Result<&mut T, crate::KernelError> {
        self.fetch(loader)?;
        Ok(Arc::make_mut(self.body.as_mut().expect("loaded")))
    }
    pub fn fetch(&mut self, loader: &mut impl Loader) -> Result<(), crate::KernelError> {
        if self.body.is_none() {
            self.body = Some(loader.load(self)?);
        }
        Ok(())
    }
    pub fn unresolved(hash: Hash32) -> Self {
        Self {
            hash: Some(hash),
            body: None,
        }
    }
    pub fn new(body: T) -> Self {
        Self {
            hash: None,
            body: Some(Arc::new(body)),
        }
    }
    pub fn edit(&mut self) -> &mut T {
        self.hash = None;
        Arc::make_mut(self.body.as_mut().expect("resolved block"))
    }
    pub fn addressed(body: T, hash: Hash32) -> Self {
        Self {
            hash: Some(hash),
            body: Some(Arc::new(body)),
        }
    }
    pub fn hash(&self) -> Hash32 {
        self.hash.expect("published blocks are sealed")
    }
}

impl<T: Content> Content for Block<T> {
    fn has_links(&self) -> bool {
        true
    }
    fn encode(&self, h: &mut Sha256) {
        self.hash().encode(h);
    }
    fn walk<W: Visitor>(&mut self, visitor: &mut W) -> Result<(), W::Error> {
        visitor.block(self)
    }
    fn share(&self, cache: &mut BlockCache) {
        // A memory copy already owns the immutable root. Register each reachable
        // Arc just once, without cloning page contents or retaining sibling forks.
        if let std::collections::hash_map::Entry::Vacant(slot) =
            cache.hot.entry((TypeId::of::<T>(), self.hash()))
        {
            let body = self.body.as_ref().expect("resolved memory block");
            slot.insert(body.clone());
            body.share(cache);
        }
    }
}
impl Visitor for BlockCache {
    type Error = std::convert::Infallible;
    fn block<T: Content>(&mut self, block: &mut Block<T>) -> Result<(), Self::Error> {
        if block.hash.is_some() {
            return Ok(());
        }
        let body = block.body.as_mut().expect("new block");
        Arc::make_mut(body).seal(self);
        let hash = body.digest();
        if let Some(cached) = self.get(hash) {
            *body = cached;
        } else {
            self.cache(hash, body.clone());
        }
        block.hash = Some(hash);
        Ok(())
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
            fn heap_bytes(&self) -> usize {
                0 $(+ self.$field.heap_bytes())+
            }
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
// Entity leaves contain no CAS links. Arc is transparent to serde and hashing.
macro_rules! entity_arc {
    ($t:ty) => {
        impl Content for Arc<$t> {
            fn heap_bytes(&self) -> usize {
                size_of::<$t>() + 2 * size_of::<usize>() + (**self).heap_bytes()
            }
            fn encode(&self, h: &mut Sha256) {
                (**self).encode(h);
            }
        }
    };
}
entity_arc!(Node);
entity_arc!(Edge);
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
    fn heap_bytes(&self) -> usize {
        match self {
            Self::Node(id) => id.heap_bytes(),
            Self::Edge(id) => id.heap_bytes(),
        }
    }
    fn encode(&self, h: &mut Sha256) {
        match self {
            Self::Node(id) => id.encode(h),
            Self::Edge(id) => id.encode(h),
        }
    }
}
impl Content for String {
    fn heap_bytes(&self) -> usize {
        self.capacity()
    }
    fn encode(&self, h: &mut Sha256) {
        (self.len() as u64).encode(h);
        h.update(self.as_bytes());
    }
}
impl Content for Value {
    fn heap_bytes(&self) -> usize {
        use meanwhile_model::EntityRef;
        match self {
            Self::Null | Self::Bool(_) | Self::Int(_) | Self::Float(_) => 0,
            Self::Decimal(d) => d.coeff.bits().div_ceil(8) as usize,
            Self::Rational(r) => {
                (r.numer().bits().div_ceil(8) + r.denom().bits().div_ceil(8)) as usize
            }
            Self::Str(s) => s.heap_bytes(),
            Self::Ref(EntityRef::Persistent { scope, id }) => scope.heap_bytes() + id.heap_bytes(),
            Self::Ref(EntityRef::Ephemeral { id, .. }) => id.heap_bytes(),
            Self::List(v) => v.heap_bytes(),
            Self::Map(m) => m.heap_bytes(),
        }
    }
    fn encode(&self, h: &mut Sha256) {
        let bytes = self.canonical_bytes();
        (bytes.len() as u64).encode(h);
        h.update(bytes);
    }
}
impl<A: Content, B: Content> Content for (A, B) {
    fn heap_bytes(&self) -> usize {
        self.0.heap_bytes() + self.1.heap_bytes()
    }
    fn encode(&self, h: &mut Sha256) {
        self.0.encode(h);
        self.1.encode(h);
    }
}
impl Content for (String, u32, Hash32) {
    fn heap_bytes(&self) -> usize {
        self.0.heap_bytes()
    }
    fn encode(&self, h: &mut Sha256) {
        self.0.encode(h);
        self.1.encode(h);
        self.2.encode(h);
    }
}
impl<T: Content> Content for Vec<T> {
    fn heap_bytes(&self) -> usize {
        self.capacity() * size_of::<T>() + self.iter().map(Content::heap_bytes).sum::<usize>()
    }
    #[cfg(feature = "graph-metrics")]
    fn metric_items(&self) -> usize {
        self.len()
    }
    #[cfg(feature = "graph-metrics")]
    fn metric_class(&self) -> &'static str {
        if TypeId::of::<T>() == TypeId::of::<AdjEntry>() {
            "adj_page"
        } else {
            "other"
        }
    }
    fn encode(&self, h: &mut Sha256) {
        (self.len() as u64).encode(h);
        for v in self {
            v.encode(h);
        }
    }
}
// Estimate std's B-tree allocation for sorted MessagePack input. Each node
// reserves 11 slots even for a one-element component map. A rightmost split
// promotes one separator per seven new keys. Internal nodes also own links.
fn tree_bytes<K, V>(mut len: usize) -> usize {
    let mut bytes = 0;
    let leaf = 2 * size_of::<usize>() + 11 * (size_of::<K>() + size_of::<V>());
    let mut node = leaf;
    while len > 0 {
        let splits = len.saturating_sub(11).div_ceil(7);
        bytes += (1 + splits) * node;
        node = leaf + 12 * size_of::<usize>();
        len = splits;
    }
    bytes
}

impl Content for BTreeSet<String> {
    fn heap_bytes(&self) -> usize {
        tree_bytes::<String, ()>(self.len()) + self.iter().map(Content::heap_bytes).sum::<usize>()
    }
    fn encode(&self, h: &mut Sha256) {
        (self.len() as u64).encode(h);
        for v in self {
            v.encode(h);
        }
    }
}
impl<K: Content + Ord, V: Content> Content for BTreeMap<K, V> {
    fn has_links(&self) -> bool {
        self.values().any(Content::has_links)
    }
    fn heap_bytes(&self) -> usize {
        tree_bytes::<K, V>(self.len())
            + self
                .iter()
                .map(|(k, v)| k.heap_bytes() + v.heap_bytes())
                .sum::<usize>()
    }
    fn encode(&self, h: &mut Sha256) {
        (self.len() as u64).encode(h);
        for (k, v) in self {
            k.encode(h);
            v.encode(h);
        }
    }
    fn walk<W: Visitor>(&mut self, visitor: &mut W) -> Result<(), W::Error> {
        for child in self.values_mut() {
            child.walk(visitor)?;
        }
        Ok(())
    }
    fn share(&self, cache: &mut BlockCache) {
        for child in self.values() {
            child.share(cache);
        }
    }
}

// The first 64 slots are embedded in the scope root. Each level consumes six
// independent bits. Full route collisions remain distinguishable by exact key.
const LEAF_SIZE: usize = 64;
#[derive(Clone, Serialize, Deserialize)]
#[serde(bound(deserialize = "K: Ord + Deserialize<'de>, V: Deserialize<'de>"))]
pub(crate) struct Hamt<K, V> {
    slots: BTreeMap<u8, Block<Shard<K, V>>>,
    len: usize,
}
#[derive(Clone, Serialize, Deserialize)]
#[serde(bound(deserialize = "K: Ord + Deserialize<'de>, V: Deserialize<'de>"))]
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
    /// Gather just the entity Arcs, so a migration callback can read the same
    /// snapshot without holding a transaction or a cache lock. HAMT order is
    /// hash order, so sorting is done by the entity reader after loading.
    pub fn values_at(&self, loader: &mut impl Loader) -> Result<Vec<V>, crate::KernelError> {
        fn gather<K: Content + Ord, V: Content>(
            map: &Hamt<K, V>,
            loader: &mut impl Loader,
            depth: usize,
            values: &mut Vec<V>,
        ) -> Result<(), crate::KernelError> {
            let invalid = || {
                crate::KernelError::new(
                    meanwhile_model::ErrorCode::StorageCorrupt,
                    "invalid entity shards",
                )
            };
            if depth >= 32 {
                return Err(invalid());
            }
            let start = values.len();
            for block in map.slots.values() {
                match &*loader.load(block)? {
                    Shard::Leaf(entries) => values.extend(entries.values().cloned()),
                    Shard::Branch(next) => gather(next, loader, depth + 1, values)?,
                }
            }
            if values.len() - start != map.len {
                return Err(invalid());
            }
            Ok(())
        }
        let mut values = Vec::new();
        gather(self, loader, 0, &mut values)?;
        Ok(values)
    }
    /// Removal can collapse a 65-entry branch. Its sibling *shards* (not their
    /// referenced subgraphs) are then needed to reconstitute the parent leaf.
    pub fn resolve_key<L: Loader>(
        &mut self,
        key: &K,
        removing: bool,
        loader: &mut L,
    ) -> Result<(), crate::KernelError> {
        if L::RESIDENT {
            return Ok(());
        }
        let mut map = self;
        for byte in key.digest().0 {
            let Some(block) = map.slots.get_mut(&(byte & 63)) else {
                return Ok(());
            };
            match block.hydrate(loader)? {
                Shard::Leaf(_) => return Ok(()),
                Shard::Branch(branch) => {
                    if removing && branch.len <= LEAF_SIZE + 1 {
                        for sibling in branch.slots.values_mut() {
                            sibling.fetch(loader)?;
                        }
                    }
                    map = branch;
                }
            }
        }
        Err(crate::KernelError::new(
            meanwhile_model::ErrorCode::StorageCorrupt,
            "invalid shard depth",
        ))
    }
    // A cold point read follows one route, without materializing sibling shards.
    pub fn read(&self, key: &K, loader: &mut impl Loader) -> Result<Option<V>, crate::KernelError> {
        #[cfg(any(test, feature = "graph-metrics"))]
        let mut timer = crate::metrics::Lookup::start();
        let mut slots = &self.slots;
        let mut shard;
        for byte in lookup_digest(key).0 {
            let Some(address) = slots.get(&(byte & 63)) else {
                return Ok(None);
            };
            #[cfg(any(test, feature = "graph-metrics"))]
            let loaded = timer.exclude(|| loader.load(address));
            #[cfg(not(any(test, feature = "graph-metrics")))]
            let loaded = loader.load(address);
            shard = loaded?;
            match &*shard {
                Shard::Leaf(entries) => return Ok(entries.get(key).cloned()),
                Shard::Branch(branch) => slots = &branch.slots,
            }
        }
        Err(crate::KernelError::new(
            meanwhile_model::ErrorCode::StorageCorrupt,
            "invalid shard depth",
        ))
    }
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
        #[cfg(any(test, feature = "graph-metrics"))]
        let _timer = crate::metrics::Lookup::start();
        let mut map = self;
        for byte in lookup_digest(key).0 {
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
impl<K: Content + Ord, V: Content> Content for Hamt<K, V> {
    fn encode(&self, h: &mut Sha256) {
        self.slots.encode(h);
    }
    links!(slots);
}
#[inline]
fn lookup_digest<K: Content>(key: &K) -> Hash32 {
    #[cfg(feature = "graph-metrics")]
    {
        crate::metrics::key_digest(key)
    }
    #[cfg(not(feature = "graph-metrics"))]
    {
        key.digest()
    }
}

impl<K: Content + Ord, V: Content> Content for Shard<K, V> {
    fn has_links(&self) -> bool {
        match self {
            Self::Leaf(rows) => rows.has_links(),
            Self::Branch(_) => true,
        }
    }
    fn heap_bytes(&self) -> usize {
        match self {
            Self::Leaf(rows) => rows.heap_bytes(),
            Self::Branch(child) => child.heap_bytes(),
        }
    }
    #[cfg(feature = "graph-metrics")]
    fn metric_items(&self) -> usize {
        match self {
            Self::Leaf(rows) => rows.len(),
            Self::Branch(h) => h.slots.len(),
        }
    }
    #[cfg(feature = "graph-metrics")]
    fn metric_class(&self) -> &'static str {
        let leaf = matches!(self, Self::Leaf(_));
        if TypeId::of::<V>() == TypeId::of::<Arc<Node>>() {
            if leaf {
                "node_leaf"
            } else {
                "node_branch"
            }
        } else if TypeId::of::<V>() == TypeId::of::<Arc<Edge>>() {
            if leaf {
                "edge_leaf"
            } else {
                "edge_branch"
            }
        } else if TypeId::of::<K>() == TypeId::of::<NodeId>() {
            if leaf {
                "adj_leaf"
            } else {
                "adj_branch"
            }
        } else {
            "other"
        }
    }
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
    fn walk<W: Visitor>(&mut self, visitor: &mut W) -> Result<(), W::Error> {
        match self {
            Self::Leaf(entries) => entries.walk(visitor),
            Self::Branch(branch) => branch.walk(visitor),
        }
    }
    fn share(&self, cache: &mut BlockCache) {
        match self {
            Self::Leaf(entries) => entries.share(cache),
            Self::Branch(branch) => branch.share(cache),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn writer_does_not_retain_parent_links_or_pin_their_children() {
        let mut cache = BlockCache::persistent();
        let body = Arc::new(123u64);
        let mut parent = Block::new(BTreeMap::from([(
            1u64,
            Block {
                hash: Some(body.digest()),
                body: Some(body.clone()),
            },
        )]));
        parent.seal(&mut cache);
        let hash = parent.hash();
        drop(parent);
        assert_eq!(Arc::strong_count(&body), 1);
        assert!(cache.get::<BTreeMap<u64, Block<u64>>>(hash).is_none());
    }

    #[test]
    fn rotating_cache_promotes_warm_pages_without_dropping_the_hot_generation() {
        let mut cache = BlockCache {
            limit: Some(2),
            ..Default::default()
        };
        let key = |n| Hash32([n; 32]);
        for i in 1u8..=3 {
            cache.cache(key(i), Arc::new(i));
        }
        assert_eq!(cache.get::<u8>(key(1)).as_deref(), Some(&1));
        cache.cache(key(4), Arc::new(4u8));
        assert!(cache.get::<u8>(key(2)).is_none());
        for i in [1u8, 3, 4] {
            assert_eq!(cache.get::<u8>(key(i)).as_deref(), Some(&i));
        }
        assert!(cache.len() <= 4);
    }

    #[test]
    fn equal_content_is_interned_and_editing_detaches_the_arc() {
        let mut cache = BlockCache::default();
        let mut a = Block::new(Value::Int(5));
        let mut b = Block::new(Value::Int(5));
        a.seal(&mut cache);
        b.seal(&mut cache);
        assert!(Arc::ptr_eq(
            a.body.as_ref().unwrap(),
            b.body.as_ref().unwrap()
        ));
        *b.edit() = Value::Int(6);
        b.seal(&mut cache);
        assert_eq!(*a, Value::Int(5));
        assert_ne!(a.hash(), b.hash());
        assert_eq!(cache.len(), 2);
    }

    #[test]
    fn exhausted_hash_route_preserves_exact_keys_and_collapses_after_delete() {
        #[derive(Clone, Eq, PartialEq, Ord, PartialOrd, Serialize, Deserialize)]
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
