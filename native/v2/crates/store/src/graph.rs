use crate::blocks::{links, Block, Content, Hamt, Loader, Resident};
use crate::indexes::{Index, Update};
use crate::pages::{Pages, PAGE_SIZE};
use crate::{
    AdjEntry, BridgeSpec, CompBitset, CompTypeId, DeliveryRecord, Direction, Edge, EdgeId,
    EntityId, EntityRef, Hash32, IndexHit, KernelError, Node, NodeId, PatchOp, Revision, ScopeId,
    ScopedChangeSet, Snapshot, Value,
};
use meanwhile_blueprint::{CompiledCompSchema, CompiledPackSet};
use meanwhile_model::ErrorCode;
use serde::{Deserialize, Serialize};
use sha2::Sha256;
use std::collections::BTreeMap;
use std::sync::Arc;

mod adjacency;
mod enums;
pub use enums::Codec as EnumCodec;
mod evolution;
mod migration;
mod patches;
mod reads;
use adjacency::Buckets;

#[derive(Serialize, Deserialize)]
pub(crate) struct Metadata {
    pub locks: Vec<(String, u32, Hash32)>,
    pub bridges: Vec<BridgeSpec>,
    bridges_hash: Hash32,
    schemas: BTreeMap<CompTypeId, CompiledCompSchema>,
    // Unlocked stores also compare the serialized metadata on reopen.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    enum_encoding: Option<u8>,
    #[serde(skip)]
    enums: enums::Codec,
    #[serde(skip)]
    pub blueprint: Option<Binding>,
}

pub(crate) struct Binding {
    pub lock: crate::BlueprintLock,
    pub id: Hash32,
    pub metadata_hash: Hash32,
}

#[derive(Clone, Serialize, Deserialize)]
pub(crate) struct Root {
    pub revision: Revision,
    pub parent: Option<Revision>,
    #[serde(skip, default = "empty_metadata")]
    pub meta: Arc<Metadata>,
    scopes: BTreeMap<ScopeId, Block<Scope>>,
    audit: BTreeMap<String, Block<Value>>,
}

fn empty_metadata() -> Arc<Metadata> {
    Root::initial(&CompiledPackSet::default(), Vec::new()).meta
}
#[derive(Clone, Default, Serialize, Deserialize)]
struct Scope {
    nodes: Hamt<NodeId, Arc<Node>>,
    edges: Hamt<EdgeId, Arc<Edge>>,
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
    // Only prepare needs the original entities. Index and adjacency writes
    // resolve paths later, against the result of preceding edits in this batch.
    pub fn resolve_changes(
        &mut self,
        changes: &ScopedChangeSet,
        loader: &mut impl Loader,
    ) -> Result<(), KernelError> {
        use PatchOp::*;
        for patch in &changes.patches {
            let scope = match patch {
                PutNode { scope, .. }
                | DeleteNode { scope, .. }
                | PutEdge { scope, .. }
                | DeleteEdge { scope, .. }
                | SetComponent { scope, .. }
                | RemoveComponent { scope, .. }
                | AppendInbox { scope, .. } => scope,
                PutAudit { .. } => continue,
            };
            if let Some(s) = self.scopes.get_mut(scope) {
                let s = s.hydrate(loader)?;
                match patch {
                    PutNode {
                        node: Node { id, .. },
                        ..
                    }
                    | DeleteNode { id, .. }
                    | SetComponent {
                        entity: EntityId::Node(id),
                        ..
                    }
                    | RemoveComponent {
                        entity: EntityId::Node(id),
                        ..
                    } => s.nodes.resolve_key(id, false, loader)?,
                    PutEdge {
                        edge: Edge { id, .. },
                        ..
                    }
                    | DeleteEdge { id, .. }
                    | SetComponent {
                        entity: EntityId::Edge(id),
                        ..
                    }
                    | RemoveComponent {
                        entity: EntityId::Edge(id),
                        ..
                    } => s.edges.resolve_key(id, false, loader)?,
                    AppendInbox { .. } | PutAudit { .. } => (),
                }
            }
        }
        for row in &changes.outbox {
            if matches!(row.kind.as_str(), "index_upsert" | "index_tombstone") {
                if let Some(s) = self.scopes.get_mut(&row.scope) {
                    s.fetch(loader)?;
                }
            }
        }
        Ok(())
    }
    pub fn metadata(&self) -> impl Serialize + '_ {
        &*self.meta
    }
    pub fn initial(packs: &CompiledPackSet, bridges: Vec<BridgeSpec>) -> Self {
        Self {
            revision: Revision(0),
            parent: None,
            meta: Arc::new(Metadata::new(packs, bridges)),
            scopes: BTreeMap::new(),
            audit: BTreeMap::new(),
        }
    }
}
impl Metadata {
    fn new(packs: &CompiledPackSet, bridges: Vec<BridgeSpec>) -> Self {
        let locks = packs
            .pack_order
            .iter()
            .map(|(name, version)| (name.clone(), *version, packs.pack_digest))
            .collect();
        Self {
            locks,
            bridges_hash: bridges.digest(),
            bridges,
            schemas: packs.comp_schemas.clone(),
            enum_encoding: (!packs.enums.is_empty()).then_some(1),
            enums: enums::Codec::new(
                &packs.comp_schemas,
                &crate::BlueprintLock::enum_layout_for(packs, None),
                &packs.enums,
            ),
            blueprint: None,
        }
    }
}
impl Root {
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
    pub fn apply(
        &mut self,
        base: &dyn Snapshot,
        changes: &mut ScopedChangeSet,
    ) -> Result<(), KernelError> {
        self.apply_with(base, changes, &mut Resident)
    }
    pub fn apply_with(
        &mut self,
        base: &dyn Snapshot,
        changes: &mut ScopedChangeSet,
        loader: &mut impl Loader,
    ) -> Result<(), KernelError> {
        self.apply_inner(base, changes, loader, None)
    }
    fn apply_inner(
        &mut self,
        base: &dyn Snapshot,
        changes: &mut ScopedChangeSet,
        loader: &mut impl Loader,
        target: Option<&CompiledPackSet>,
    ) -> Result<(), KernelError> {
        let meta = self.meta.clone();
        let staged = patches::prepare(base, &meta.schemas, std::mem::take(&mut changes.patches))?;
        for ((scope, id), node) in staged.nodes {
            let nodes = &mut self.scope(scope).nodes;
            if let Some(mut node) = node {
                meta.enums.encode(&mut node.components)?;
                nodes.insert(id, Arc::new(node));
            } else {
                nodes.resolve_key(&id, true, loader)?;
                nodes.remove(&id);
            }
        }
        for ((scope, id), edge) in staged.edges {
            let graph = self.scope(scope);
            if let Some(mut edge) = edge {
                meta.enums.encode(&mut edge.components)?;
                graph.put_edge(edge, &meta, loader)?;
            } else {
                graph.edges.resolve_key(&id, true, loader)?;
                if let Some(old) = graph.edges.remove(&id) {
                    graph.adjacency(&old, &meta, false, loader)?;
                }
            }
        }
        for (key, value) in staged.audit {
            self.audit.insert(key, Block::new(value));
        }
        let mut deliveries = staged.deliveries;
        deliveries.sort_by_key(|d| d.at_seq);
        for mut delivery in deliveries {
            delivery.at_rev = self.revision;
            let graph = self.scope(delivery.target_scope.clone());
            graph.delivered = graph
                .delivered
                .checked_add(1)
                .ok_or_else(|| invalid("inbox exhausted"))?;
            graph.inbox.fetch(loader)?;
            let pages = graph.inbox.edit();
            pages.resolve_key(&graph.delivered, loader)?;
            pages.insert(graph.delivered, delivery);
        }
        for entry in &changes.outbox {
            if let Some(update) = patches::checked_update(entry)? {
                if let Some(packs) = target {
                    self.validate_row(&entry.scope, &update, packs, loader)?;
                }
                if update.row.is_none()
                    && !self
                        .scopes
                        .get(&entry.scope)
                        .is_some_and(|s| s.indexes.contains_key(update.index))
                {
                    continue;
                }
                let indexes = &mut self.scope(entry.scope.clone()).indexes;
                let idx = indexes.entry(update.index.to_owned()).or_default();
                idx.fetch(loader)?;
                let idx = idx.edit();
                idx.replace(update.id, update.row, loader)?;
                if idx.is_empty() {
                    indexes.remove(update.index);
                }
            } else if target.is_some() {
                return Err(invalid("blueprint changes only accept index rows"));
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
pub(crate) fn persistent(value: &Value) -> Result<(), KernelError> {
    match value {
        Value::Ref(EntityRef::Ephemeral { .. }) => Err(ephemeral()),
        Value::Map(items) => items.values().try_for_each(persistent),
        Value::List(items) => items.iter().try_for_each(persistent),
        _ => Ok(()),
    }
}

impl Scope {
    fn put_edge(
        &mut self,
        edge: Edge,
        meta: &Metadata,
        loader: &mut impl Loader,
    ) -> Result<(), KernelError> {
        if let Some(old) = self.edges.get(&edge.id) {
            if old.src == edge.src
                && old.dst == edge.dst
                && old.generation == edge.generation
                && old.components.keys().eq(edge.components.keys())
            {
                self.edges.insert(edge.id.clone(), Arc::new(edge));
                return Ok(());
            }
            self.adjacency(&old.clone(), meta, false, loader)?;
        }
        self.adjacency(&edge, meta, true, loader)?;
        self.edges.insert(edge.id.clone(), Arc::new(edge));
        Ok(())
    }
}

fn component_mask(edge: &Edge) -> CompBitset {
    let mut bits = CompBitset::default();
    for &id in edge.components.keys() {
        bits.insert(id);
    }
    bits
}

impl Content for Scope {
    #[cfg(feature = "graph-metrics")]
    fn metric_class(&self) -> &'static str {
        "scope"
    }
    fn encode(&self, h: &mut Sha256) {
        self.nodes.encode(h);
        self.edges.encode(h);
        self.adj_out.encode(h);
        self.adj_in.encode(h);
        self.indexes.encode(h);
        self.inbox.encode(h);
        self.delivered.encode(h);
    }
    links!(nodes, edges, adj_out, adj_in, indexes, inbox);
}
impl Content for Root {
    fn encode(&self, h: &mut Sha256) {
        if let Some(binding) = &self.meta.blueprint {
            use sha2::Digest;
            h.update(b"meanwhile/root/config/4\0");
            binding.id.encode(h);
            binding.metadata_hash.encode(h);
        }
        self.revision.encode(h);
        self.parent.unwrap_or(Revision(0)).encode(h);
        self.meta.locks.encode(h);
        self.meta.bridges_hash.encode(h);
        self.scopes.encode(h);
        self.audit.encode(h);
    }
    links!(scopes, audit);
}
