use crate::blocks::{Block, Content, Hamt, Loader, Visitor};
use crate::indexes::{Index, Update};
use crate::pages::{Pages, PAGE_SIZE};
use crate::{
    AdjEntry, BridgeSpec, CompBitset, CompTypeId, DeliveryRecord, Direction, Edge, EdgeId,
    EntityId, EntityRef, Hash32, IndexHit, KernelError, Node, NodeId, PatchOp, Revision, ScopeId,
    ScopedChangeSet, Snapshot, Value,
};
use meanwhile_blueprint::{CompiledCompSchema, CompiledPackSet, TargetKind};
use meanwhile_model::ErrorCode;
use serde::{Deserialize, Serialize};
use sha2::Sha256;
use std::cmp::Reverse;
use std::collections::{BTreeMap, BinaryHeap};
use std::sync::Arc;

#[derive(Serialize)]
struct Metadata {
    locks: Vec<(String, u32, Hash32)>,
    bridges: Vec<BridgeSpec>,
    bridges_hash: Hash32,
    schemas: BTreeMap<CompTypeId, CompiledCompSchema>,
}

#[derive(Clone, Serialize, Deserialize)]
pub(crate) struct Root {
    pub revision: Revision,
    pub parent: Option<Revision>,
    #[serde(skip, default = "empty_metadata")]
    meta: Arc<Metadata>,
    scopes: BTreeMap<ScopeId, Block<Scope>>,
    audit: BTreeMap<String, Block<Value>>,
}

fn empty_metadata() -> Arc<Metadata> {
    Root::initial(&CompiledPackSet::default(), Vec::new()).meta
}
type Buckets = Hamt<NodeId, BTreeMap<CompTypeId, Pages<EdgeId, AdjEntry>>>;
#[derive(Clone, Default, Serialize, Deserialize)]
struct Scope {
    nodes: Hamt<NodeId, Node>,
    edges: Hamt<EdgeId, Edge>,
    unindexed_edges: u64,
    adj_out: Buckets,
    adj_in: Buckets,
    indexes: BTreeMap<String, Block<Index>>,
    inbox: Block<Pages<u64, DeliveryRecord>>,
    delivered: u64,
}

impl Root {
    pub fn materialized(&self) -> bool {
        self.scopes.values().all(|s| s.body.is_some())
            && self.audit.values().all(|v| v.body.is_some())
    }
    pub fn release_pages(&mut self) {
        for child in self.scopes.values_mut() {
            child.body = None;
        }
        for child in self.audit.values_mut() {
            child.body = None;
        }
    }
    pub fn resolve_changes<W: Visitor>(
        &mut self,
        changes: &ScopedChangeSet,
        visitor: &mut W,
    ) -> Result<(), W::Error> {
        use PatchOp::*;
        for patch in &changes.patches {
            match patch {
                PutNode { scope, .. }
                | DeleteNode { scope, .. }
                | PutEdge { scope, .. }
                | DeleteEdge { scope, .. }
                | SetComponent { scope, .. }
                | RemoveComponent { scope, .. }
                | AppendInbox { scope, .. } => self.resolve_scope(scope, visitor)?,
                PutAudit { .. } => (),
            }
        }
        for row in &changes.outbox {
            if matches!(row.kind.as_str(), "index_upsert" | "index_tombstone") {
                self.resolve_scope(&row.scope, visitor)?;
            }
        }
        Ok(())
    }
    pub fn node_at(
        &self,
        scope: &ScopeId,
        id: &NodeId,
        loader: &mut impl Loader,
    ) -> Result<Option<Node>, KernelError> {
        let Some(s) = self.scopes.get(scope) else {
            return Ok(None);
        };
        loader.load(s)?.nodes.read(id, loader)
    }
    pub fn edge_at(
        &self,
        scope: &ScopeId,
        id: &EdgeId,
        loader: &mut impl Loader,
    ) -> Result<Option<Edge>, KernelError> {
        let Some(s) = self.scopes.get(scope) else {
            return Ok(None);
        };
        loader.load(s)?.edges.read(id, loader)
    }
    pub fn resolve_scope<W: Visitor>(
        &mut self,
        scope: &ScopeId,
        visitor: &mut W,
    ) -> Result<(), W::Error> {
        if let Some(s) = self.scopes.get_mut(scope) {
            s.walk(visitor)?;
        }
        Ok(())
    }
    pub fn resolve_audit<W: Visitor>(
        &mut self,
        key: &str,
        visitor: &mut W,
    ) -> Result<(), W::Error> {
        if let Some(v) = self.audit.get_mut(key) {
            v.walk(visitor)?;
        }
        Ok(())
    }
    pub fn metadata(&self) -> impl Serialize + '_ {
        &*self.meta
    }
    pub fn bind(&mut self, initial: &Self) {
        self.meta = initial.meta.clone();
    }
    pub fn initial(packs: &CompiledPackSet, bridges: Vec<BridgeSpec>) -> Self {
        let locks = packs
            .pack_order
            .iter()
            .map(|(name, version)| (name.clone(), *version, packs.pack_digest))
            .collect();
        let meta = Metadata {
            locks,
            bridges_hash: bridges.digest(),
            bridges,
            schemas: packs.comp_schemas.clone(),
        };
        Self {
            revision: Revision(0),
            parent: None,
            meta: Arc::new(meta),
            scopes: BTreeMap::new(),
            audit: BTreeMap::new(),
        }
    }
    pub fn successor(&self, revision: Revision, parent: Revision) -> Self {
        Self {
            revision,
            parent: Some(parent),
            ..self.clone()
        }
    }
    fn scope(&mut self, id: ScopeId) -> &mut Scope {
        self.scopes.entry(id).or_default().edit()
    }

    /// Work on an unpublished root. No cache, history or log mutations until
    /// every patch and every outbox row has succeeded.
    pub fn apply(&mut self, changes: &mut ScopedChangeSet) -> Result<(), KernelError> {
        let schemas = self.meta.clone();
        let mut deliveries = Vec::new();
        for patch in changes.patches.drain(..) {
            match patch {
                PatchOp::PutNode { scope, node } => {
                    schemas.check(&node.components, false)?;
                    self.scope(scope).nodes.insert(node.id.clone(), node);
                }
                PatchOp::DeleteNode { scope, id } => {
                    self.scope(scope).nodes.remove(&id).ok_or_else(missing)?;
                }
                PatchOp::PutEdge { scope, edge } => self.scope(scope).put_edge(edge, &schemas)?,
                PatchOp::DeleteEdge { scope, id } => {
                    let graph = self.scope(scope);
                    let old = graph.edges.remove(&id).ok_or_else(missing)?;
                    graph.adjacency(&old, &schemas, false);
                }
                PatchOp::SetComponent {
                    scope,
                    entity,
                    comp,
                    value,
                } => self
                    .scope(scope)
                    .component(entity, comp, Some(value), &schemas)?,
                PatchOp::RemoveComponent {
                    scope,
                    entity,
                    comp,
                } => self.scope(scope).component(entity, comp, None, &schemas)?,
                PatchOp::PutAudit { key, value } => {
                    persistent(&value)?;
                    self.audit.insert(key, Block::new(value));
                }
                PatchOp::AppendInbox {
                    scope,
                    mut delivery,
                } => {
                    if scope != delivery.target_scope {
                        return Err(invalid("delivery target mismatch"));
                    }
                    persistent(&delivery.payload)?;
                    delivery.at_rev = self.revision;
                    deliveries.push(delivery);
                }
            }
        }
        deliveries.sort_by_key(|d| d.at_seq);
        for delivery in deliveries {
            let graph = self.scope(delivery.target_scope.clone());
            graph.delivered = graph
                .delivered
                .checked_add(1)
                .ok_or_else(|| invalid("inbox exhausted"))?;
            graph.inbox.edit().insert(graph.delivered, delivery);
        }
        for entry in &changes.outbox {
            persistent(&entry.payload)?;
            if matches!(entry.entity, Some(EntityRef::Ephemeral { .. })) {
                return Err(ephemeral());
            }
            if let Some(update) = Update::parse(entry)? {
                if update.row.is_none()
                    && !self
                        .scopes
                        .get(&entry.scope)
                        .is_some_and(|s| s.indexes.contains_key(update.index))
                {
                    continue;
                }
                let indexes = &mut self.scope(entry.scope.clone()).indexes;
                let idx = indexes.entry(update.index.to_owned()).or_default().edit();
                idx.replace(update.id, update.row);
                if idx.is_empty() {
                    indexes.remove(update.index);
                }
            }
        }
        Ok(())
    }
}

fn missing() -> KernelError {
    KernelError::new(ErrorCode::NotFound, "missing entity or component")
}
fn invalid(message: &str) -> KernelError {
    KernelError::new(ErrorCode::SchemaInvalid, message)
}
fn ephemeral() -> KernelError {
    KernelError::new(
        ErrorCode::EphemeralWriteForbidden,
        "ephemeral data cannot be persisted",
    )
}
fn persistent(value: &Value) -> Result<(), KernelError> {
    match value {
        Value::Ref(EntityRef::Ephemeral { .. }) => Err(ephemeral()),
        Value::Map(items) => items.values().try_for_each(persistent),
        Value::List(items) => items.iter().try_for_each(persistent),
        _ => Ok(()),
    }
}

impl Metadata {
    fn check(
        &self,
        components: &BTreeMap<CompTypeId, Value>,
        edge: bool,
    ) -> Result<(), KernelError> {
        if edge && components.is_empty() {
            return Err(invalid("edge requires a component"));
        }
        for (id, value) in components {
            persistent(value)?;
            if let Some(schema) = self.schemas.get(id) {
                if schema.ephemeral {
                    return Err(ephemeral());
                }
                if matches!(
                    (&schema.target, edge),
                    (TargetKind::Node, true) | (TargetKind::Edge, false)
                ) {
                    return Err(invalid("component target mismatch"));
                }
                if !schema.requires.iter().all(|c| components.contains_key(c)) {
                    return Err(invalid("missing required component"));
                }
            }
        }
        Ok(())
    }
}

impl Scope {
    fn component(
        &mut self,
        entity: EntityId,
        comp: CompTypeId,
        value: Option<Value>,
        meta: &Metadata,
    ) -> Result<(), KernelError> {
        let apply = |components: &mut BTreeMap<CompTypeId, Value>| -> Result<(), KernelError> {
            if let Some(value) = value {
                components.insert(comp, value);
            } else {
                components.remove(&comp).ok_or_else(missing)?;
            }
            Ok(())
        };
        match entity {
            EntityId::Node(id) => {
                let mut node = self.nodes.get(&id).ok_or_else(missing)?.clone();
                apply(&mut node.components)?;
                meta.check(&node.components, false)?;
                self.nodes.insert(id, node);
            }
            EntityId::Edge(id) => {
                let mut edge = self.edges.get(&id).ok_or_else(missing)?.clone();
                apply(&mut edge.components)?;
                self.put_edge(edge, meta)?;
            }
        }
        Ok(())
    }
    fn put_edge(&mut self, edge: Edge, meta: &Metadata) -> Result<(), KernelError> {
        meta.check(&edge.components, true)?;
        if let Some(old) = self.edges.get(&edge.id) {
            if old.src == edge.src
                && old.dst == edge.dst
                && old.generation == edge.generation
                && old.components.keys().eq(edge.components.keys())
            {
                self.edges.insert(edge.id.clone(), edge);
                return Ok(());
            }
            self.adjacency(&old.clone(), meta, false);
        }
        self.adjacency(&edge, meta, true);
        self.edges.insert(edge.id.clone(), edge);
        Ok(())
    }
    fn adjacency(&mut self, edge: &Edge, meta: &Metadata, add: bool) {
        let bits = component_mask(edge);
        let mut indexed = false;
        // Bucket keys retain full-width IDs, including IDs outside the bitset.
        for &comp in edge
            .components
            .keys()
            .filter(|c| meta.schemas.get(c).is_some_and(|s| s.edge_index))
        {
            indexed = true;
            for (adj, node, peer) in [
                (&mut self.adj_out, &edge.src, &edge.dst),
                (&mut self.adj_in, &edge.dst, &edge.src),
            ] {
                let buckets = adj.entry(node);
                let pages = buckets.entry(comp).or_default();
                if add {
                    pages.insert(
                        edge.id.clone(),
                        AdjEntry {
                            edge_id: edge.id.clone(),
                            peer: peer.clone(),
                            generation: edge.generation,
                            comp_bitset: bits,
                        },
                    );
                } else {
                    pages.remove(&edge.id);
                    if pages.is_empty() {
                        buckets.remove(&comp);
                    }
                    if buckets.is_empty() {
                        adj.remove(node);
                    }
                }
            }
        }
        if !indexed {
            if add {
                self.unindexed_edges += 1;
            } else {
                self.unindexed_edges -= 1;
            }
        }
    }
    fn scan(
        &self,
        node: &NodeId,
        dir: Direction,
        comp: Option<CompTypeId>,
        page: u32,
    ) -> (Vec<AdjEntry>, bool) {
        let mut sources = Vec::new();
        for (adj, include) in [
            (&self.adj_out, dir != Direction::Incoming),
            (&self.adj_in, dir != Direction::Outgoing),
        ] {
            if !include {
                continue;
            }
            if let Some(buckets) = adj.get(node) {
                if let Some(c) = comp {
                    sources.extend(buckets.get(&c));
                } else {
                    sources.extend(buckets.values());
                }
            }
        }
        let offset = (page as usize).saturating_mul(PAGE_SIZE);
        let mut result = if comp.is_none() && self.unindexed_edges != 0 {
            // A generic traversal must also see edges without any indexed
            // component. Merge the edge shards only on this fallback path.
            let mut leaves = Vec::new();
            self.edges.leaves(&mut leaves);
            merge(leaves)
                .filter_map(|edge| {
                    if dir != Direction::Incoming && &edge.src == node {
                        Some((edge, &edge.dst))
                    } else if dir != Direction::Outgoing && &edge.dst == node {
                        Some((edge, &edge.src))
                    } else {
                        None
                    }
                })
                .skip(offset)
                .take(PAGE_SIZE + 1)
                .map(|(edge, peer)| AdjEntry {
                    edge_id: edge.id.clone(),
                    peer: peer.clone(),
                    generation: edge.generation,
                    comp_bitset: component_mask(edge),
                })
                .collect()
        } else if let [source] = sources.as_slice() {
            source.window(offset, PAGE_SIZE + 1)
        } else {
            merge(sources.into_iter().map(Pages::iter).collect())
                .skip(offset)
                .take(PAGE_SIZE + 1)
                .cloned()
                .collect()
        };
        let more = result.len() > PAGE_SIZE;
        result.truncate(PAGE_SIZE);
        (result, more)
    }
}

fn component_mask(edge: &Edge) -> CompBitset {
    let mut bits = CompBitset::default();
    for &id in edge.components.keys() {
        bits.insert(id);
    }
    bits
}

// Keep just the head of each sorted stream, deduplicating across directions
// and components before applying pagination.
fn merge<'a, T: 'a>(
    mut streams: Vec<impl Iterator<Item = (&'a EdgeId, &'a T)> + 'a>,
) -> impl Iterator<Item = &'a T> {
    let mut heap = BinaryHeap::new();
    let mut heads = Vec::new();
    for (i, stream) in streams.iter_mut().enumerate() {
        let head = stream.next();
        if let Some((key, _)) = head {
            heap.push(Reverse((key, i)));
        }
        heads.push(head);
    }
    let mut prev = None;
    std::iter::from_fn(move || loop {
        let Reverse((key, i)) = heap.pop()?;
        let (_, row) = heads[i].take()?;
        heads[i] = streams[i].next();
        if let Some((next, _)) = heads[i] {
            heap.push(Reverse((next, i)));
        }
        if prev.replace(key) != Some(key) {
            return Some(row);
        }
    })
}

impl Snapshot for Block<Root> {
    fn revision(&self) -> Revision {
        self.revision
    }
    fn locked_packs(&self) -> &[(String, u32, Hash32)] {
        &self.meta.locks
    }
    fn bridges(&self) -> &[BridgeSpec] {
        &self.meta.bridges
    }
    fn scope_root_hash(&self, scope: &ScopeId) -> Result<Option<Hash32>, KernelError> {
        Ok(self.scopes.get(scope).map(Block::hash))
    }
    fn read_node(&self, scope: &ScopeId, id: &NodeId) -> Result<Option<Node>, KernelError> {
        Ok(self
            .scopes
            .get(scope)
            .and_then(|s| s.nodes.get(id))
            .cloned())
    }
    fn read_edge(&self, scope: &ScopeId, id: &EdgeId) -> Result<Option<Edge>, KernelError> {
        Ok(self
            .scopes
            .get(scope)
            .and_then(|s| s.edges.get(id))
            .cloned())
    }
    fn scan_adj(
        &self,
        scope: &ScopeId,
        node: &NodeId,
        dir: Direction,
        comp: Option<CompTypeId>,
        page: u32,
    ) -> Result<(Vec<AdjEntry>, bool), KernelError> {
        Ok(self
            .scopes
            .get(scope)
            .map(|s| s.scan(node, dir, comp, page))
            .unwrap_or_default())
    }
    fn read_ordered_entries(
        &self,
        scope: &ScopeId,
        index_name: &str,
        prefix: &[Value],
    ) -> Result<Vec<IndexHit>, KernelError> {
        Ok(self
            .scopes
            .get(scope)
            .and_then(|s| s.indexes.get(index_name))
            .map(|i| i.ordered(scope, prefix))
            .unwrap_or_default())
    }
    fn read_search_postings(
        &self,
        scope: &ScopeId,
        search_name: &str,
        term: &str,
    ) -> Result<Vec<(EntityRef, u32)>, KernelError> {
        Ok(self
            .scopes
            .get(scope)
            .and_then(|s| s.indexes.get(search_name))
            .map(|i| i.postings(scope, term))
            .unwrap_or_default())
    }
    fn read_inbox(
        &self,
        scope: &ScopeId,
        after_seq: u64,
        limit: u32,
    ) -> Result<Vec<DeliveryRecord>, KernelError> {
        let Some(first) = after_seq.checked_add(1) else {
            return Ok(Vec::new());
        };
        let Some(s) = self.scopes.get(scope) else {
            return Ok(Vec::new());
        };
        Ok(s.inbox
            .from(&first)
            .take(limit as usize)
            .map(|(_, d)| d.clone())
            .collect())
    }
    fn read_audit(&self, key: &str) -> Result<Option<Value>, KernelError> {
        Ok(self.audit.get(key).map(|v| (**v).clone()))
    }
}

impl Content for Scope {
    fn encode(&self, h: &mut Sha256) {
        self.nodes.encode(h);
        self.edges.encode(h);
        self.unindexed_edges.encode(h);
        self.adj_out.encode(h);
        self.adj_in.encode(h);
        self.indexes.encode(h);
        self.inbox.encode(h);
        self.delivered.encode(h);
    }
    fn walk<W: Visitor>(&mut self, visitor: &mut W) -> Result<(), W::Error> {
        self.nodes.walk(visitor)?;
        self.edges.walk(visitor)?;
        self.adj_out.walk(visitor)?;
        self.adj_in.walk(visitor)?;
        self.indexes.walk(visitor)?;
        self.inbox.walk(visitor)
    }
}
impl Content for Root {
    fn encode(&self, h: &mut Sha256) {
        self.revision.encode(h);
        self.parent.unwrap_or(Revision(0)).encode(h);
        self.meta.locks.encode(h);
        self.meta.bridges_hash.encode(h);
        self.scopes.encode(h);
        self.audit.encode(h);
    }
    fn walk<W: Visitor>(&mut self, visitor: &mut W) -> Result<(), W::Error> {
        self.scopes.walk(visitor)?;
        self.audit.walk(visitor)
    }
}
