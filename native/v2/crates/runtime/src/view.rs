//! Request-local graph. Only the redacting facade implements the reader traits.
use crate::EphemeralBatch;
use meanwhile_blueprint::CompiledPackSet;
use meanwhile_compute::{EdgeFilter, EdgeSummary, GraphView};
use meanwhile_model::{
    ActionPerm, AuthorityToken, BudgetKind, BudgetMeter, CompBitset, CompTypeId, Direction, Edge,
    EntityId, EntityRef, ErrorCode, Hash32, KernelError, Node, NodeId, ScopeGrant, ScopeId, Value,
};
use meanwhile_store::Snapshot;
use sha2::{Digest, Sha256};
use std::cell::RefCell;
use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::sync::Arc;

mod adjacency;
mod collections;
mod indexes;
mod overlay;
#[cfg(test)]
mod tests;

type Components = BTreeMap<CompTypeId, Value>;
pub(crate) enum Created {
    Node,
    Edge { src: NodeId, dst: NodeId },
}

#[derive(Default)]
pub(crate) struct WorkingSetOverlay {
    // Full components for new entities, edited components for snapshot entities.
    pub components: BTreeMap<EntityRef, Components>,
    pub created: BTreeMap<EntityRef, Created>,
    pub deleted: BTreeSet<EntityRef>,
    pub incident: BTreeMap<EntityRef, BTreeSet<EntityRef>>,
}

impl WorkingSetOverlay {
    pub fn new() -> Self {
        Self::default()
    }

    // A new edge or a newly attached component can introduce membership in
    // a bucket that the snapshot's adjacency scan cannot yet return.
    pub fn track_edge(&mut self, scope: &ScopeId, edge: &EntityRef, src: &NodeId, dst: &NodeId) {
        for node in [src, dst] {
            self.incident
                .entry(persistent_node(scope, node))
                .or_default()
                .insert(edge.clone());
        }
    }
}
pub(crate) type View<'a> = RedactingView<CompositeGraphView<'a>>;

pub(crate) struct CompositeGraphView<'a> {
    snapshot: &'a dyn Snapshot,
    packs: &'a CompiledPackSet,
    token: &'a AuthorityToken,
    working: &'a WorkingSetOverlay,
    overlays: overlay::OverlaySet<'a>,
    cache: RefCell<ViewCache<'a>>,
    overflow_edges: bool,
}

// Membership records the visibility decision too: None means missing or denied.
// Entries are valid only for this immutable snapshot, token and working set.
#[derive(Default)]
struct ViewCache<'a> {
    nodes: HashMap<EntityRef, Option<(Shared<'a, Node>, &'a ScopeGrant)>>,
    edges: HashMap<EntityRef, Option<(Arc<LinkedEdge<'a>>, &'a ScopeGrant)>>,
}

pub(crate) struct RedactingView<G> {
    inner: G,
}

pub(crate) fn view<'a>(
    snapshot: &'a dyn Snapshot,
    packs: &'a CompiledPackSet,
    token: &'a AuthorityToken,
    working: &'a WorkingSetOverlay,
    overlays: &'a [EphemeralBatch],
) -> Result<View<'a>, KernelError> {
    // Persistent keys sort before ephemeral ones. Avoid walking the entire
    // transaction for each expression evaluation.
    if matches!(
        working.components.keys().next_back(),
        Some(EntityRef::Ephemeral { .. })
    ) {
        return Err(KernelError::new(
            ErrorCode::EphemeralWriteForbidden,
            "read-only overlay",
        ));
    }
    Ok(RedactingView {
        inner: CompositeGraphView {
            snapshot,
            packs,
            token,
            working,
            overlays: overlay::OverlaySet::mount(packs, token, overlays)?,
            cache: RefCell::default(),
            overflow_edges: packs
                .comp_schemas
                .range(CompTypeId(CompBitset::BITS)..)
                .any(|(_, schema)| {
                    !schema.ephemeral && schema.target != meanwhile_blueprint::TargetKind::Node
                }),
        },
    })
}

fn grant<'a>(token: &'a AuthorityToken, scope: &ScopeId) -> Option<&'a ScopeGrant> {
    token
        .scope_grants
        .get(scope)
        .filter(|g| g.perms.contains(&ActionPerm::Read))
}

fn readable_scopes(token: &AuthorityToken) -> impl Iterator<Item = &ScopeId> {
    token
        .scope_grants
        .iter()
        .filter_map(|(scope, g)| g.perms.contains(&ActionPerm::Read).then_some(scope))
}

pub(crate) fn view_version(
    snapshot: &dyn Snapshot,
    token: &AuthorityToken,
) -> Result<Hash32, KernelError> {
    let mut digest = Sha256::new();
    // BTreeMap order, fixed-size roots only. No revision, absent scopes or audit state.
    for scope in readable_scopes(token) {
        if let Some(root) = snapshot.scope_root_hash(scope)? {
            digest.update(root.0);
        }
    }
    Ok(Hash32(digest.finalize().into()))
}

fn entity_id(entity: &EntityRef) -> &EntityId {
    match entity {
        EntityRef::Persistent { id, .. } | EntityRef::Ephemeral { id, .. } => id,
    }
}

fn persistent_node(scope: &ScopeId, id: &NodeId) -> EntityRef {
    EntityRef::Persistent {
        scope: scope.clone(),
        id: EntityId::Node(id.clone()),
    }
}

#[derive(Clone)]
enum Shared<'a, T> {
    Persistent(Arc<T>),
    Overlay(&'a T),
}

impl<T> std::ops::Deref for Shared<'_, T> {
    type Target = T;

    fn deref(&self) -> &T {
        match self {
            Self::Persistent(value) => value,
            Self::Overlay(value) => value,
        }
    }
}

struct LinkedEdge<'a> {
    edge: Shared<'a, Edge>,
    src: EntityRef,
    dst: EntityRef,
}

impl<'a> CompositeGraphView<'a> {
    fn node(&self, entity: &EntityRef) -> Result<Option<Shared<'a, Node>>, KernelError> {
        let EntityId::Node(id) = entity_id(entity) else {
            return Ok(None);
        };
        match entity {
            EntityRef::Persistent { scope, .. } => {
                if self.working.deleted.contains(entity) {
                    return Ok(None);
                }
                let mut node = if self.working.created.contains_key(entity) {
                    Some(Arc::new(Node {
                        id: id.clone(),
                        generation: meanwhile_model::Generation(1),
                        components: Components::new(),
                    }))
                } else {
                    self.snapshot.read_node_arc(scope, id)?
                };
                if let (Some(n), Some(changes)) = (&mut node, self.working.components.get(entity)) {
                    Arc::make_mut(n).components.extend(changes.clone());
                }
                Ok(node.map(Shared::Persistent))
            }
            EntityRef::Ephemeral { .. } => Ok(self
                .overlays
                .nodes
                .get(entity)
                .copied()
                .map(Shared::Overlay)),
        }
    }

    fn edge(&self, entity: &EntityRef) -> Result<Option<Arc<LinkedEdge<'a>>>, KernelError> {
        let EntityId::Edge(id) = entity_id(entity) else {
            return Ok(None);
        };
        match entity {
            EntityRef::Persistent { scope, .. } => {
                if self.working.deleted.contains(entity) {
                    return Ok(None);
                }
                let mut edge =
                    if let Some(Created::Edge { src, dst }) = self.working.created.get(entity) {
                        Arc::new(Edge {
                            id: id.clone(),
                            generation: meanwhile_model::Generation(1),
                            components: Components::new(),
                            src: src.clone(),
                            dst: dst.clone(),
                        })
                    } else if let Some(edge) = self.snapshot.read_edge_arc(scope, id)? {
                        edge
                    } else {
                        return Ok(None);
                    };
                if let Some(changes) = self.working.components.get(entity) {
                    Arc::make_mut(&mut edge).components.extend(changes.clone());
                }
                Ok(Some(Arc::new(LinkedEdge {
                    src: persistent_node(scope, &edge.src),
                    dst: persistent_node(scope, &edge.dst),
                    edge: Shared::Persistent(edge),
                })))
            }
            EntityRef::Ephemeral { .. } => Ok(self.overlays.edges.get(entity).cloned()),
        }
    }
}

// Evaluate every tag on the original, merged fields, including fields that
// will subsequently be removed. Conflicting labels must not widen access.
fn allows(g: &ScopeGrant, components: &Components) -> bool {
    if !components.is_empty() && components.keys().all(|id| g.hidden_comps.contains(id)) {
        return false;
    }
    let Some(tags) = &g.allowed_tags else {
        return true;
    };
    !tags.is_empty()
        && tags.iter().all(|(name, allowed)| {
            let mut found = false;
            for component in components.values() {
                let Value::Map(fields) = component else {
                    continue;
                };
                if let Some(value) = fields.get(name) {
                    if !matches!(value, Value::Str(s) if allowed.contains(s)) {
                        return false;
                    }
                    found = true;
                }
            }
            found
        })
}

impl<'a> View<'a> {
    pub(crate) fn scopes(&self) -> Vec<ScopeId> {
        readable_scopes(self.inner.token).cloned().collect()
    }

    fn authority(&self, entity: &EntityRef) -> Option<(&'a ScopeId, &'a ScopeGrant)> {
        let scope = match entity {
            EntityRef::Persistent { scope, .. } => scope,
            EntityRef::Ephemeral { overlay, .. } => self.inner.overlays.scopes.get(overlay)?,
        };
        self.inner
            .token
            .scope_grants
            .get_key_value(scope)
            .filter(|(_, g)| g.perms.contains(&ActionPerm::Read))
    }

    pub(crate) fn scope(&self, entity: &EntityRef) -> Option<ScopeId> {
        self.authority(entity).map(|(scope, _)| scope.clone())
    }

    pub(crate) fn validate(&self, value: &Value, ty: &str) -> Result<(), KernelError> {
        crate::validate_value_in(value, ty, &self.inner.packs.enums, &|entity| {
            self.visible(entity)
        })
    }

    pub(crate) fn charge_overlays(&self, budget: &mut BudgetMeter) -> Result<(), KernelError> {
        for entity in self.inner.overlays.nodes.keys() {
            if self.visible(entity)? {
                budget.charge(BudgetKind::Nodes, 1)?;
            }
        }
        Ok(())
    }

    // Visibility never expands field references. Even a cycle of refs needs
    // only the entity's own fields and (for an edge) its two endpoints.
    pub(crate) fn visible(&self, entity: &EntityRef) -> Result<bool, KernelError> {
        match entity_id(entity) {
            EntityId::Node(_) => Ok(self.readable_node(entity)?.is_some()),
            EntityId::Edge(_) => Ok(self.readable_edge(entity)?.is_some()),
        }
    }

    fn readable_node(
        &self,
        entity: &EntityRef,
    ) -> Result<Option<(Shared<'a, Node>, &'a ScopeGrant)>, KernelError> {
        if let Some(hit) = self.inner.cache.borrow().nodes.get(entity) {
            return Ok(hit.clone());
        }
        let Some((_, g)) = self.authority(entity) else {
            return Ok(None);
        };
        let result = self
            .inner
            .node(entity)?
            .filter(|node| allows(g, &node.components))
            .map(|node| (node, g));
        self.inner
            .cache
            .borrow_mut()
            .nodes
            .insert(entity.clone(), result.clone());
        Ok(result)
    }

    fn readable_edge(
        &self,
        entity: &EntityRef,
    ) -> Result<Option<(Arc<LinkedEdge<'a>>, &'a ScopeGrant)>, KernelError> {
        if let Some(hit) = self.inner.cache.borrow().edges.get(entity) {
            return Ok(hit.clone());
        }
        let Some((_, g)) = self.authority(entity) else {
            return Ok(None);
        };
        let result = match self.inner.edge(entity)? {
            Some(link)
                if !link.edge.components.is_empty()
                    && allows(g, &link.edge.components)
                    && self.readable_node(&link.src)?.is_some()
                    && self.readable_node(&link.dst)?.is_some() =>
            {
                Some((link, g))
            }
            _ => None,
        };
        self.inner
            .cache
            .borrow_mut()
            .edges
            .insert(entity.clone(), result.clone());
        Ok(result)
    }

    // Preserve the actual references: an overlay anchor may have a persistent
    // endpoint, which cannot be reconstructed from the edge's local node IDs.
    pub(crate) fn visible_endpoints(
        &self,
        edge: &EntityRef,
    ) -> Result<Option<(EntityRef, EntityRef)>, KernelError> {
        Ok(self
            .readable_edge(edge)?
            .map(|(link, _)| (link.src.clone(), link.dst.clone())))
    }

    fn redact(&self, g: &ScopeGrant, components: &mut Components) -> Result<(), KernelError> {
        components.retain(|comp, _| !g.hidden_comps.contains(comp));
        for (comp, value) in components {
            self.redact_component(g, *comp, value)?;
        }
        Ok(())
    }

    fn redact_component(
        &self,
        g: &ScopeGrant,
        comp: CompTypeId,
        value: &mut Value,
    ) -> Result<(), KernelError> {
        if let (Some(hidden), Value::Map(fields)) = (g.redacted_fields.get(&comp), &mut *value) {
            fields.retain(|name, _| !hidden.contains(name));
        }
        self.redact_refs(value)?;
        Ok(())
    }

    // Drop inaccessible entries, including nested ones, before a list length
    // or map membership can be observed. A standalone ref becomes null.
    fn redact_refs(&self, value: &mut Value) -> Result<bool, KernelError> {
        match value {
            Value::Ref(entity) if !self.visible(entity)? => {
                *value = Value::Null;
                return Ok(false);
            }
            Value::List(items) => {
                let mut kept = 0;
                for i in 0..items.len() {
                    if self.redact_refs(&mut items[i])? {
                        items.swap(kept, i);
                        kept += 1;
                    }
                }
                items.truncate(kept);
            }
            Value::Map(fields) => {
                let mut removed = Vec::new();
                for (key, field) in fields.iter_mut() {
                    if !self.redact_refs(field)? {
                        removed.push(key.clone());
                    }
                }
                for key in removed {
                    fields.remove(&key);
                }
            }
            _ => {}
        }
        Ok(true)
    }
}

impl GraphView for View<'_> {
    fn node(&self, id: EntityRef) -> Result<Option<Node>, KernelError> {
        let Some((node, g)) = self.readable_node(&id)? else {
            return Ok(None);
        };
        let mut node = (*node).clone();
        self.redact(g, &mut node.components)?;
        Ok(Some(node))
    }

    fn edge(&self, id: EntityRef) -> Result<Option<Edge>, KernelError> {
        let Some((link, g)) = self.readable_edge(&id)? else {
            return Ok(None);
        };
        let mut edge = (*link.edge).clone();
        self.redact(g, &mut edge.components)?;
        Ok(Some(edge))
    }

    fn component(&self, id: EntityRef, comp: CompTypeId) -> Result<Option<Value>, KernelError> {
        let Some((_, g)) = self.authority(&id) else {
            return Ok(None);
        };
        if g.hidden_comps.contains(&comp) {
            return Ok(None);
        }
        // A field read must not follow references from unrelated components.
        let mut value = match entity_id(&id) {
            EntityId::Node(_) => self
                .readable_node(&id)?
                .and_then(|(n, _)| n.components.get(&comp).cloned()),
            EntityId::Edge(_) => self
                .readable_edge(&id)?
                .and_then(|(e, _)| e.edge.components.get(&comp).cloned()),
        };
        if let Some(v) = &mut value {
            self.redact_component(g, comp, v)?;
        }
        Ok(value)
    }

    fn edges(
        &self,
        node: EntityRef,
        dir: Direction,
        filter: &EdgeFilter,
    ) -> Result<Vec<EdgeSummary>, KernelError> {
        self.adjacent(&node, dir, filter)
    }
}
