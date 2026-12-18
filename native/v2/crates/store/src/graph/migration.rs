use super::*;
use crate::blocks::Visitor;
use crate::migration::{Rows, RECEIPT_LOCK};

// Earlier programs stored posting lists and a reverse row for each entity.
// Decode every old child under its original CAS type before discarding it.
// These structures are never used to answer a query or write a new index.
#[derive(Clone, Serialize, Deserialize)]
struct LegacyIndex {
    ordered: Pages<(Vec<Value>, EntityId), u8>,
    search: Hamt<String, Pages<EntityId, u32>>,
    rows: Hamt<EntityId, LegacyRow>,
}

#[derive(Clone, Serialize, Deserialize)]
enum LegacyRow {
    Ordered(Vec<Value>),
    Search(BTreeMap<String, u32>),
}

impl Content for LegacyRow {
    fn encode(&self, h: &mut Sha256) {
        match self {
            Self::Ordered(key) => {
                0u8.encode(h);
                key.encode(h);
            }
            Self::Search(terms) => {
                1u8.encode(h);
                terms.encode(h);
            }
        }
    }
}
impl Content for LegacyIndex {
    fn encode(&self, h: &mut Sha256) {
        self.ordered.encode(h);
        self.search.encode(h);
        self.rows.encode(h);
    }
    links!(ordered, search, rows);
}

// config/2 only. Preserve both the MessagePack field order and the old CAS
// digest, including derived pages we will discard. Arc is wire-transparent.
type LegacyBuckets = Hamt<NodeId, BTreeMap<CompTypeId, Pages<EdgeId, AdjEntry>>>;
#[derive(Clone, Serialize, Deserialize)]
struct LegacyScope {
    nodes: Hamt<NodeId, Arc<Node>>,
    edges: Hamt<EdgeId, Arc<Edge>>,
    unindexed_edges: u64,
    adj_out: LegacyBuckets,
    adj_in: LegacyBuckets,
    indexes: BTreeMap<String, Block<LegacyIndex>>,
    inbox: Block<Pages<u64, DeliveryRecord>>,
    delivered: u64,
}

impl Content for LegacyScope {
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
    links!(nodes, edges, adj_out, adj_in, indexes, inbox);
}

fn entries<K: Content + Ord, V: Content>(map: &Hamt<K, V>) -> impl Iterator<Item = (&K, &V)> {
    let mut leaves = vec![];
    map.leaves(&mut leaves);
    leaves.into_iter().flatten()
}

impl Root {
    /// Config/3 predates the document index. Scope headers and adjacency
    /// stayed identical, but the indexed children have a different CAS type.
    pub(crate) fn read_posting_graph(
        &mut self,
        reader: &mut (impl Visitor<Error = KernelError> + Loader),
    ) -> Result<(), KernelError> {
        self.audit.walk(reader)?;
        for block in self.scopes.values_mut() {
            let scope = block.hydrate(reader)?;
            for (_, index) in std::mem::take(&mut scope.indexes) {
                Block::<LegacyIndex>::unresolved(index.hash()).walk(reader)?;
            }
            scope.walk(reader)?;
        }
        Ok(())
    }

    /// Working::load has authenticated the unchanged root header. Resolve each
    /// scope under its original type, then derive both directions from edges.
    pub(crate) fn upgrade_v2(
        &mut self,
        reader: &mut impl Visitor<Error = KernelError>,
    ) -> Result<(), KernelError> {
        self.audit.walk(reader)?;
        for block in self.scopes.values_mut() {
            let mut old = Block::<LegacyScope>::unresolved(block.hash());
            old.walk(reader)?;
            let mut scope = Scope {
                nodes: old.nodes.clone(),
                edges: old.edges.clone(),
                inbox: old.inbox.clone(),
                delivered: old.delivered,
                ..Default::default()
            };
            for (id, node) in entries(&old.nodes) {
                if id != &node.id {
                    return Err(invalid("node key mismatch"));
                }
            }
            for (id, edge) in entries(&old.edges) {
                if id != &edge.id
                    || old.nodes.get(&edge.src).is_none()
                    || old.nodes.get(&edge.dst).is_none()
                {
                    return Err(invalid("edge key or endpoint mismatch"));
                }
                scope.adjacency(edge, &self.meta, true, &mut crate::blocks::Resident)?;
            }
            *block = Block::new(scope);
        }
        Ok(())
    }

    /// Compare the cold destination to the source by logical component identity,
    /// independently of page boundaries, physical IDs and derived indexes.
    pub(crate) fn verify_rebuild(
        &self,
        new: &Root,
        layout: &BTreeMap<CompTypeId, CompTypeId>,
    ) -> Result<(), KernelError> {
        let changed = || KernelError::new(ErrorCode::StorageCorrupt, "historical graph changed");
        let same_fields = |old: &BTreeMap<CompTypeId, Value>, new: &BTreeMap<CompTypeId, Value>| {
            old.len() == new.len()
                && old.iter().all(|(id, value)| {
                    layout.get(id).and_then(|mapped| new.get(mapped)) == Some(value)
                })
        };
        if self.revision != new.revision
            || self.parent != new.parent
            || self.scopes.keys().ne(new.scopes.keys())
            || self
                .audit
                .iter()
                .any(|(k, v)| new.audit.get(k).map(Block::hash) != Some(v.hash()))
        {
            return Err(changed());
        }
        for (scope, old) in &self.scopes {
            let data = &new.scopes[scope];
            if old.delivered != data.delivered || old.inbox.hash() != data.inbox.hash() {
                return Err(changed());
            }
            if entries(&old.nodes).count() != entries(&data.nodes).count()
                || entries(&old.edges).count() != entries(&data.edges).count()
            {
                return Err(changed());
            }
            for (id, node) in entries(&old.nodes) {
                let other = data.nodes.get(id).ok_or_else(changed)?;
                if node.id != other.id
                    || node.generation != other.generation
                    || !same_fields(&node.components, &other.components)
                {
                    return Err(changed());
                }
            }
            for (id, edge) in entries(&old.edges) {
                let other = data.edges.get(id).ok_or_else(changed)?;
                if edge.id != other.id
                    || edge.generation != other.generation
                    || edge.src != other.src
                    || edge.dst != other.dst
                    || !same_fields(&edge.components, &other.components)
                {
                    return Err(changed());
                }
            }
        }
        Ok(())
    }

    /// Recreate all derived state, including adjacency masks. Neither the old
    /// indexes nor the historical outbox are authoritative for membership.
    pub(crate) fn rebuild(
        &self,
        initial: &Root,
        layout: &BTreeMap<CompTypeId, CompTypeId>,
        receipt_lock: Option<Value>,
        rows: &Rows<'_>,
    ) -> Result<Self, KernelError> {
        let mut root = Self {
            revision: self.revision,
            parent: self.parent,
            audit: self.audit.clone(),
            ..initial.clone()
        };
        if receipt_lock.is_some() && root.audit.contains_key(RECEIPT_LOCK) {
            return Err(invalid("reserved migration audit key already present"));
        }
        if let Some(lock) = receipt_lock {
            root.audit.insert(RECEIPT_LOCK.into(), Block::new(lock));
        }
        let remap = |components: &BTreeMap<CompTypeId, Value>| {
            components
                .iter()
                .map(|(id, value)| {
                    let new = *layout
                        .get(id)
                        .ok_or_else(|| invalid("unknown stored component"))?;
                    Ok((new, value.clone()))
                })
                .collect::<Result<BTreeMap<_, _>, KernelError>>()
        };
        let mut patches = vec![];
        for (scope, data) in &self.scopes {
            let target = root.scope(scope.clone());
            target.inbox = data.inbox.clone();
            target.delivered = data.delivered;
            for (id, node) in entries(&data.nodes) {
                if id != &node.id {
                    return Err(invalid("node key mismatch"));
                }
                let node = Node {
                    components: remap(&node.components)?,
                    ..Node::clone(node)
                };
                patches.push(PatchOp::PutNode {
                    scope: scope.clone(),
                    node,
                });
            }
            for (id, edge) in entries(&data.edges) {
                if id != &edge.id
                    || data.nodes.get(&edge.src).is_none()
                    || data.nodes.get(&edge.dst).is_none()
                {
                    return Err(invalid("edge key or endpoint mismatch"));
                }
                let edge = Edge {
                    components: remap(&edge.components)?,
                    ..Edge::clone(edge)
                };
                patches.push(PatchOp::PutEdge {
                    scope: scope.clone(),
                    edge,
                });
            }
        }
        root.apply(
            &Block::new(initial.clone()),
            &mut ScopedChangeSet {
                patches,
                outbox: vec![],
            },
        )?;
        let snapshot = Block::new(root.clone());
        let mut outbox = vec![];
        for (scope, data) in &root.scopes {
            let mut emit = |id, components| {
                rows(
                    &snapshot,
                    &EntityRef::Persistent {
                        scope: scope.clone(),
                        id,
                    },
                    components,
                    &mut outbox,
                )
            };
            for (id, node) in entries(&data.nodes) {
                emit(EntityId::Node(id.clone()), &node.components)?;
            }
            for (id, edge) in entries(&data.edges) {
                emit(EntityId::Edge(id.clone()), &edge.components)?;
            }
        }
        root.apply(
            &snapshot,
            &mut ScopedChangeSet {
                patches: vec![],
                outbox,
            },
        )?;
        Ok(root)
    }
}
