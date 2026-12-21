//! Direct, schema-validated graph editing for World Graph authoring in Studio.
//! Enforces the same structural, redaction, retirement, protected-entity, and
//! index-maintenance invariants as TransactionPipeline, inside a single CAS commit.
use crate::pipeline::{retired_key, TransactionPipeline};
use crate::view::{self, Created, WorkingSetOverlay};
use crate::{check_lock, missing, RuntimeEngine};
use meanwhile_blueprint::{CompiledCompSchema, CompiledPackSet, TargetKind};
use meanwhile_compute::GraphView;
use meanwhile_model::{
    ActionPerm, AuthorityToken, BudgetLimit, BudgetMeter, CompTypeId, Direction, Edge, EdgeId,
    EntityId, EntityRef, ErrorCode, Generation, Hash32, KernelError, Node, NodeId, Purpose,
    Revision, ScopeId, Value,
};
use meanwhile_store::{OutboxEntry, PatchOp, Receipt, ScopedChangeSet, Snapshot, WorldStore};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, BTreeSet};

const MAX_OPS: usize = 256;

#[derive(Clone, Debug, Deserialize)]
#[serde(tag = "op", rename_all = "snake_case", deny_unknown_fields)]
pub enum GraphEditOp {
    CreateNode {
        scope: ScopeId,
        id: NodeId,
        #[serde(default)]
        components: BTreeMap<String, BTreeMap<String, Value>>,
    },
    DeleteNode {
        scope: ScopeId,
        id: NodeId,
        #[serde(default)]
        cascade_edges: bool,
    },
    CreateEdge {
        scope: ScopeId,
        id: EdgeId,
        src: NodeId,
        dst: NodeId,
        components: BTreeMap<String, BTreeMap<String, Value>>,
    },
    DeleteEdge {
        scope: ScopeId,
        id: EdgeId,
    },
    SetComponent {
        target: EntityRef,
        comp: String,
        #[serde(default)]
        fields: BTreeMap<String, Value>,
    },
    RemoveComponent {
        target: EntityRef,
        comp: String,
    },
}

#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct GraphEditRequest {
    pub branch: String,
    pub expected_rev: Revision,
    pub request_id: String,
    pub token: AuthorityToken,
    pub ops: Vec<GraphEditOp>,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize)]
pub struct GraphEditResult {
    pub branch: String,
    pub revision: u64,
    pub replayed: bool,
    pub applied_ops: usize,
    pub deleted_edges: Vec<EntityRef>,
}

fn denied() -> KernelError {
    KernelError::new(ErrorCode::Unauthorized, "permission denied")
}

fn bad(msg: impl Into<String>) -> KernelError {
    KernelError::new(ErrorCode::SchemaInvalid, msg.into())
}

fn persistent_scope(entity: &EntityRef) -> Result<(&ScopeId, &EntityId), KernelError> {
    match entity {
        EntityRef::Persistent { scope, id } => Ok((scope, id)),
        EntityRef::Ephemeral { .. } => Err(KernelError::new(
            ErrorCode::EphemeralWriteForbidden,
            "read-only entity",
        )),
    }
}

fn check_scope_author(token: &AuthorityToken, scope: &ScopeId) -> Result<(), KernelError> {
    let grant = token.scope_grants.get(scope).ok_or_else(denied)?;
    if ![ActionPerm::Read, ActionPerm::Write, ActionPerm::Author]
        .iter()
        .all(|p| grant.perms.contains(p))
    {
        return Err(denied());
    }
    Ok(())
}

fn check_structural_access(token: &AuthorityToken, scope: &ScopeId) -> Result<(), KernelError> {
    check_scope_author(token, scope)?;
    let grant = token.scope_grants.get(scope).ok_or_else(denied)?;
    if grant.allowed_tags.is_some()
        || !grant.hidden_comps.is_empty()
        || grant.redacted_fields.values().any(|f| !f.is_empty())
    {
        return Err(denied());
    }
    Ok(())
}

fn resolve_comp<'a>(
    packs: &'a CompiledPackSet,
    name: &str,
    edge: bool,
) -> Result<(CompTypeId, &'a CompiledCompSchema), KernelError> {
    let &comp = packs
        .comp_by_name
        .get(name)
        .ok_or_else(|| bad(format!("unknown component: {name}")))?;
    let schema = packs
        .comp_schemas
        .get(&comp)
        .ok_or_else(|| bad(format!("missing schema for component: {name}")))?;
    if schema.ephemeral {
        return Err(KernelError::new(
            ErrorCode::EphemeralWriteForbidden,
            format!("component {name} is read-only"),
        ));
    }
    if matches!(
        (&schema.target, edge),
        (TargetKind::Node, true) | (TargetKind::Edge, false)
    ) {
        return Err(bad(format!(
            "component {name} cannot be attached to {}",
            if edge { "edge" } else { "node" }
        )));
    }
    Ok((comp, schema))
}

fn request_digest(req: &GraphEditRequest, pack_digest: Hash32) -> Hash32 {
    let mut h = Sha256::new();
    h.update(b"meanwhile.v2.graph_edit\0");
    h.update(pack_digest.0);
    h.update(req.expected_rev.0.to_be_bytes());
    for text in [
        &req.branch,
        &req.request_id,
        &format!("{:?}", req.token),
    ] {
        h.update(Value::Str(text.clone()).canonical_bytes());
    }
    for op in &req.ops {
        match op {
            GraphEditOp::CreateNode {
                scope,
                id,
                components,
            } => {
                h.update(b"cn");
                h.update(Value::Str(scope.0.clone()).canonical_bytes());
                h.update(Value::Str(id.0.clone()).canonical_bytes());
                for (comp, fields) in components {
                    h.update(Value::Str(comp.clone()).canonical_bytes());
                    h.update(Value::Map(fields.clone()).canonical_bytes());
                }
            }
            GraphEditOp::DeleteNode {
                scope,
                id,
                cascade_edges,
            } => {
                h.update(b"dn");
                h.update(Value::Str(scope.0.clone()).canonical_bytes());
                h.update(Value::Str(id.0.clone()).canonical_bytes());
                h.update([u8::from(*cascade_edges)]);
            }
            GraphEditOp::CreateEdge {
                scope,
                id,
                src,
                dst,
                components,
            } => {
                h.update(b"ce");
                h.update(Value::Str(scope.0.clone()).canonical_bytes());
                h.update(Value::Str(id.0.clone()).canonical_bytes());
                h.update(Value::Str(src.0.clone()).canonical_bytes());
                h.update(Value::Str(dst.0.clone()).canonical_bytes());
                for (comp, fields) in components {
                    h.update(Value::Str(comp.clone()).canonical_bytes());
                    h.update(Value::Map(fields.clone()).canonical_bytes());
                }
            }
            GraphEditOp::DeleteEdge { scope, id } => {
                h.update(b"de");
                h.update(Value::Str(scope.0.clone()).canonical_bytes());
                h.update(Value::Str(id.0.clone()).canonical_bytes());
            }
            GraphEditOp::SetComponent {
                target,
                comp,
                fields,
            } => {
                h.update(b"sc");
                h.update(Value::Ref(target.clone()).canonical_bytes());
                h.update(Value::Str(comp.clone()).canonical_bytes());
                h.update(Value::Map(fields.clone()).canonical_bytes());
            }
            GraphEditOp::RemoveComponent { target, comp } => {
                h.update(b"rc");
                h.update(Value::Ref(target.clone()).canonical_bytes());
                h.update(Value::Str(comp.clone()).canonical_bytes());
            }
        }
    }
    Hash32(h.finalize().into())
}

fn tombstone_indexes(
    packs: &CompiledPackSet,
    scope: &ScopeId,
    entity: &EntityRef,
    revision: Revision,
    comps: impl IntoIterator<Item = CompTypeId>,
    outbox: &mut Vec<OutboxEntry>,
) {
    let comp_set: BTreeSet<CompTypeId> = comps.into_iter().collect();
    let indexes = packs
        .indexes
        .iter()
        .map(|(name, spec)| (name, spec.target_component))
        .chain(
            packs
                .search_indexes
                .iter()
                .map(|(name, spec)| (name, spec.target_component)),
        );
    for (name, comp) in indexes {
        if comp_set.contains(&comp) {
            outbox.push(OutboxEntry {
                outbox_seq: 0,
                revision,
                scope: scope.clone(),
                kind: "index_tombstone".into(),
                entity: Some(entity.clone()),
                payload: Value::Map(BTreeMap::from([(
                    "index".into(),
                    Value::Str(name.clone()),
                )])),
            });
        }
    }
}

fn entity_exists(
    snapshot: &dyn Snapshot,
    working: &WorkingSetOverlay,
    target: &EntityRef,
) -> Result<bool, KernelError> {
    if working.deleted.contains(target) {
        return Ok(false);
    }
    if working.created.contains_key(target) {
        return Ok(true);
    }
    let (scope, id) = persistent_scope(target)?;
    Ok(match id {
        EntityId::Node(id) => snapshot.read_node_arc(scope, id)?.is_some(),
        EntityId::Edge(id) => snapshot.read_edge_arc(scope, id)?.is_some(),
    })
}

fn current_component(
    snapshot: &dyn Snapshot,
    working: &WorkingSetOverlay,
    removed: &BTreeMap<EntityRef, BTreeSet<CompTypeId>>,
    target: &EntityRef,
    comp: CompTypeId,
) -> Result<Option<Value>, KernelError> {
    if removed
        .get(target)
        .is_some_and(|set| set.contains(&comp))
    {
        return Ok(None);
    }
    if let Some(value) = working.components.get(target).and_then(|m| m.get(&comp)) {
        return Ok(Some(value.clone()));
    }
    if working.created.contains_key(target) {
        return Ok(None);
    }
    let (scope, id) = persistent_scope(target)?;
    Ok(match id {
        EntityId::Node(id) => snapshot
            .read_node(scope, id)?
            .ok_or_else(missing)?
            .components
            .remove(&comp),
        EntityId::Edge(id) => snapshot
            .read_edge(scope, id)?
            .ok_or_else(missing)?
            .components
            .remove(&comp),
    })
}

fn effective_component_ids(
    snapshot: &dyn Snapshot,
    working: &WorkingSetOverlay,
    removed: &BTreeMap<EntityRef, BTreeSet<CompTypeId>>,
    target: &EntityRef,
) -> Result<BTreeSet<CompTypeId>, KernelError> {
    let mut ids = BTreeSet::new();
    if !working.created.contains_key(target) {
        let (scope, id) = persistent_scope(target)?;
        match id {
            EntityId::Node(id) => {
                if let Some(node) = snapshot.read_node(scope, id)? {
                    ids.extend(node.components.keys().copied());
                }
            }
            EntityId::Edge(id) => {
                if let Some(edge) = snapshot.read_edge(scope, id)? {
                    ids.extend(edge.components.keys().copied());
                }
            }
        }
    }
    if let Some(added) = working.components.get(target) {
        ids.extend(added.keys().copied());
    }
    if let Some(gone) = removed.get(target) {
        for id in gone {
            ids.remove(id);
        }
    }
    Ok(ids)
}

fn delete_edge_internal(
    protected: &BTreeSet<EntityRef>,
    snapshot: &dyn Snapshot,
    packs: &CompiledPackSet,
    token: &AuthorityToken,
    working: &mut WorkingSetOverlay,
    removed: &mut BTreeMap<EntityRef, BTreeSet<CompTypeId>>,
    changes: &mut ScopedChangeSet,
    scope: &ScopeId,
    id: &EdgeId,
) -> Result<EntityRef, KernelError> {
    let target = EntityRef::Persistent {
        scope: scope.clone(),
        id: EntityId::Edge(id.clone()),
    };
    if protected.contains(&target) {
        return Err(denied());
    }
    let visible = view::view(snapshot, packs, token, working, &[])?.visible(&target)?;
    if !visible {
        return Err(missing());
    }
    if !working.created.contains_key(&target) {
        let edge = snapshot.read_edge(scope, id)?.ok_or_else(missing)?;
        changes.patches.push(PatchOp::DeleteEdge {
            scope: scope.clone(),
            id: id.clone(),
        });
        tombstone_indexes(
            packs,
            scope,
            &target,
            snapshot.revision(),
            edge.components.keys().copied(),
            &mut changes.outbox,
        );
    }
    changes.patches.push(PatchOp::PutAudit {
        key: retired_key(&target),
        value: Value::Bool(true),
    });
    working.components.remove(&target);
    removed.remove(&target);
    working.deleted.insert(target.clone());
    Ok(target)
}

impl RuntimeEngine {
    pub fn edit_graph(
        &self,
        store: &dyn WorldStore,
        packs: &CompiledPackSet,
        req: GraphEditRequest,
    ) -> Result<GraphEditResult, KernelError> {
        if req.request_id.is_empty() || req.ops.is_empty() {
            return Err(bad("empty request_id or ops"));
        }
        if req.ops.len() > MAX_OPS {
            return Err(KernelError::new(
                ErrorCode::BudgetExceeded,
                "too many graph edit operations",
            ));
        }
        if !matches!(
            req.token.purpose,
            Purpose::UserWrite | Purpose::BackgroundSync | Purpose::AgentAssist
        ) {
            return Err(denied());
        }
        let digest = request_digest(&req, packs.pack_digest);
        if let Some(receipt) = store.get_receipt(&req.request_id)? {
            if receipt.request_digest != digest {
                return Err(KernelError::new(
                    ErrorCode::IdempotencyConflict,
                    "request ID reused",
                ));
            }
            let deleted_edges = match receipt.payload {
                Value::Map(mut m) => match m.remove("deleted_edges") {
                    Some(Value::List(items)) => items
                        .into_iter()
                        .filter_map(|v| match v {
                            Value::Ref(r) => Some(r),
                            _ => None,
                        })
                        .collect(),
                    _ => vec![],
                },
                _ => vec![],
            };
            return Ok(GraphEditResult {
                branch: req.branch,
                revision: receipt.revision.0,
                replayed: true,
                applied_ops: req.ops.len(),
                deleted_edges,
            });
        }

        let snapshot = store.open_snapshot(&req.branch, None)?;
        check_lock(snapshot.as_ref(), packs)?;
        if snapshot.revision() != req.expected_rev {
            return Err(KernelError::new(
                ErrorCode::VersionConflict,
                "branch advanced",
            ));
        }

        let mut working = WorkingSetOverlay::new();
        let mut removed: BTreeMap<EntityRef, BTreeSet<CompTypeId>> = BTreeMap::new();
        let mut changes = ScopedChangeSet {
            patches: vec![],
            outbox: vec![],
        };
        let mut deleted_edges = Vec::new();
        let mut budget = BudgetMeter::new(BudgetLimit::default());

        for op in &req.ops {
            match op {
                GraphEditOp::CreateNode {
                    scope,
                    id,
                    components,
                } => {
                    check_structural_access(&req.token, scope)?;
                    if id.0.trim().is_empty() {
                        return Err(bad("empty node id"));
                    }
                    let target = EntityRef::Persistent {
                        scope: scope.clone(),
                        id: EntityId::Node(id.clone()),
                    };
                    if entity_exists(snapshot.as_ref(), &working, &target)?
                        || snapshot.read_node_arc(scope, id)?.is_some()
                        || working.created.contains_key(&target)
                        || snapshot.read_audit(&retired_key(&target))?.is_some()
                    {
                        return Err(KernelError::new(
                            ErrorCode::GuardRejected,
                            format!("node ID unavailable: {}", id.0),
                        ));
                    }
                    let mut built = BTreeMap::new();
                    let graph = view::view(snapshot.as_ref(), packs, &req.token, &working, &[])?;
                    for (name, fields) in components {
                        let (comp, _) = resolve_comp(packs, name, false)?;
                        let value = TransactionPipeline::merge_fields(
                            comp,
                            &graph,
                            None,
                            fields.clone(),
                            &mut budget,
                        )?;
                        built.insert(comp, value);
                    }
                    working.created.insert(target.clone(), Created::Node);
                    working.components.insert(target, built);
                }
                GraphEditOp::CreateEdge {
                    scope,
                    id,
                    src,
                    dst,
                    components,
                } => {
                    check_structural_access(&req.token, scope)?;
                    if id.0.trim().is_empty() {
                        return Err(bad("empty edge id"));
                    }
                    if components.is_empty() {
                        return Err(bad("edge requires at least one component"));
                    }
                    let target = EntityRef::Persistent {
                        scope: scope.clone(),
                        id: EntityId::Edge(id.clone()),
                    };
                    if entity_exists(snapshot.as_ref(), &working, &target)?
                        || snapshot.read_edge_arc(scope, id)?.is_some()
                        || working.created.contains_key(&target)
                        || snapshot.read_audit(&retired_key(&target))?.is_some()
                    {
                        return Err(KernelError::new(
                            ErrorCode::GuardRejected,
                            format!("edge ID unavailable: {}", id.0),
                        ));
                    }
                    let graph = view::view(snapshot.as_ref(), packs, &req.token, &working, &[])?;
                    for node_id in [src, dst] {
                        let node_ref = EntityRef::Persistent {
                            scope: scope.clone(),
                            id: EntityId::Node(node_id.clone()),
                        };
                        if !graph.visible(&node_ref)? {
                            return Err(KernelError::new(
                                ErrorCode::NotFound,
                                format!("endpoint node not found: {}", node_id.0),
                            ));
                        }
                    }
                    let mut built = BTreeMap::new();
                    for (name, fields) in components {
                        let (comp, _) = resolve_comp(packs, name, true)?;
                        let value = TransactionPipeline::merge_fields(
                            comp,
                            &graph,
                            None,
                            fields.clone(),
                            &mut budget,
                        )?;
                        built.insert(comp, value);
                    }
                    working.track_edge(scope, &target, src, dst);
                    working.created.insert(
                        target.clone(),
                        Created::Edge {
                            src: src.clone(),
                            dst: dst.clone(),
                        },
                    );
                    working.components.insert(target, built);
                }
                GraphEditOp::DeleteEdge { scope, id } => {
                    check_structural_access(&req.token, scope)?;
                    let deleted = delete_edge_internal(
                        &self.protected,
                        snapshot.as_ref(),
                        packs,
                        &req.token,
                        &mut working,
                        &mut removed,
                        &mut changes,
                        scope,
                        id,
                    )?;
                    deleted_edges.push(deleted);
                }
                GraphEditOp::DeleteNode {
                    scope,
                    id,
                    cascade_edges,
                } => {
                    check_structural_access(&req.token, scope)?;
                    let target = EntityRef::Persistent {
                        scope: scope.clone(),
                        id: EntityId::Node(id.clone()),
                    };
                    if self.protected.contains(&target) {
                        return Err(denied());
                    }
                    if !view::view(snapshot.as_ref(), packs, &req.token, &working, &[])?
                        .visible(&target)?
                    {
                        return Err(missing());
                    }
                    let mut incident: BTreeSet<EdgeId> = BTreeSet::new();
                    if let Some(edges) = working.incident.get(&target) {
                        for edge_ref in edges {
                            if !working.deleted.contains(edge_ref) {
                                if let (_, EntityId::Edge(eid)) = persistent_scope(edge_ref)? {
                                    incident.insert(eid.clone());
                                }
                            }
                        }
                    }
                    if !working.created.contains_key(&target) {
                        for dir in [Direction::Incoming, Direction::Outgoing] {
                            let mut page = 0u32;
                            loop {
                                let (entries, more) =
                                    snapshot.scan_adj(scope, id, dir, None, page)?;
                                for entry in entries {
                                    let edge_ref = EntityRef::Persistent {
                                        scope: scope.clone(),
                                        id: EntityId::Edge(entry.edge_id.clone()),
                                    };
                                    if !working.deleted.contains(&edge_ref) {
                                        incident.insert(entry.edge_id);
                                    }
                                }
                                if !more {
                                    break;
                                }
                                page = page.checked_add(1).ok_or_else(|| {
                                    KernelError::new(
                                        ErrorCode::BudgetExceeded,
                                        "too many incident edges",
                                    )
                                })?;
                            }
                        }
                    }
                    if !incident.is_empty() && !cascade_edges {
                        return Err(KernelError::new(
                            ErrorCode::GuardRejected,
                            format!(
                                "delete {} incident edge(s) first",
                                incident.len()
                            ),
                        ));
                    }
                    for edge_id in incident {
                        let deleted = delete_edge_internal(
                            &self.protected,
                            snapshot.as_ref(),
                            packs,
                            &req.token,
                            &mut working,
                            &mut removed,
                            &mut changes,
                            scope,
                            &edge_id,
                        )?;
                        deleted_edges.push(deleted);
                    }
                    if !working.created.contains_key(&target) {
                        let node = snapshot.read_node(scope, id)?.ok_or_else(missing)?;
                        changes.patches.push(PatchOp::DeleteNode {
                            scope: scope.clone(),
                            id: id.clone(),
                        });
                        tombstone_indexes(
                            packs,
                            scope,
                            &target,
                            snapshot.revision(),
                            node.components.keys().copied(),
                            &mut changes.outbox,
                        );
                    }
                    changes.patches.push(PatchOp::PutAudit {
                        key: retired_key(&target),
                        value: Value::Bool(true),
                    });
                    working.components.remove(&target);
                    removed.remove(&target);
                    working.deleted.insert(target);
                }
                GraphEditOp::SetComponent {
                    target,
                    comp: comp_name,
                    fields,
                } => {
                    let (scope, id) = persistent_scope(target)?;
                    check_scope_author(&req.token, scope)?;
                    let is_edge = matches!(id, EntityId::Edge(_));
                    let (comp, schema) = resolve_comp(packs, comp_name, is_edge)?;
                    let grant = req.token.scope_grants.get(scope).ok_or_else(denied)?;
                    if grant.hidden_comps.contains(&comp)
                        || grant
                            .redacted_fields
                            .get(&comp)
                            .is_some_and(|s| !s.is_empty())
                    {
                        return Err(denied());
                    }
                    let graph = view::view(snapshot.as_ref(), packs, &req.token, &working, &[])?;
                    if !graph.visible(target)? {
                        return Err(missing());
                    }
                    let current =
                        current_component(snapshot.as_ref(), &working, &removed, target, comp)?;
                    let mut new_membership = None;
                    if current.is_none() && schema.edge_index && !working.created.contains_key(target)
                    {
                        if let EntityId::Edge(eid) = id {
                            if let Some(edge) = snapshot.read_edge(scope, eid)? {
                                new_membership = Some((edge.src, edge.dst));
                            }
                        }
                    }
                    let value = TransactionPipeline::merge_fields(
                        comp,
                        &graph,
                        current,
                        fields.clone(),
                        &mut budget,
                    )?;
                    if let Some((src, dst)) = new_membership {
                        working.track_edge(scope, target, &src, &dst);
                    }
                    if let Some(gone) = removed.get_mut(target) {
                        gone.remove(&comp);
                    }
                    working
                        .components
                        .entry(target.clone())
                        .or_default()
                        .insert(comp, value);
                    // Recheck visibility after tag edits.
                    let visible = view::view(snapshot.as_ref(), packs, &req.token, &working, &[])?
                        .component(target.clone(), comp)?;
                    if visible.is_none() {
                        return Err(denied());
                    }
                }
                GraphEditOp::RemoveComponent {
                    target,
                    comp: comp_name,
                } => {
                    let (scope, id) = persistent_scope(target)?;
                    check_structural_access(&req.token, scope)?;
                    let is_edge = matches!(id, EntityId::Edge(_));
                    let (comp, _) = resolve_comp(packs, comp_name, is_edge)?;
                    let graph = view::view(snapshot.as_ref(), packs, &req.token, &working, &[])?;
                    if !graph.visible(target)? {
                        return Err(missing());
                    }
                    let comp_ids =
                        effective_component_ids(snapshot.as_ref(), &working, &removed, target)?;
                    if !comp_ids.contains(&comp) {
                        return Err(missing());
                    }
                    if is_edge && comp_ids.len() <= 1 {
                        return Err(KernelError::new(
                            ErrorCode::GuardRejected,
                            "edge requires at least one component; delete the edge instead",
                        ));
                    }
                    if let Some(added) = working.components.get_mut(target) {
                        added.remove(&comp);
                    }
                    if !working.created.contains_key(target) {
                        removed.entry(target.clone()).or_default().insert(comp);
                    }
                }
            }
        }

        // Materialize surviving changes into PatchOps and index outbox entries.
        let graph = view::view(snapshot.as_ref(), packs, &req.token, &working, &[])?;
        for (entity, comps) in &working.components {
            if working.deleted.contains(entity) {
                continue;
            }
            let (scope, id) = persistent_scope(entity)?;
            if let Some(created) = working.created.get(entity) {
                let patch = match (id, created) {
                    (EntityId::Node(nid), Created::Node) => PatchOp::PutNode {
                        scope: scope.clone(),
                        node: Node {
                            id: nid.clone(),
                            generation: Generation(1),
                            components: comps.clone(),
                        },
                    },
                    (EntityId::Edge(eid), Created::Edge { src, dst }) => PatchOp::PutEdge {
                        scope: scope.clone(),
                        edge: Edge {
                            id: eid.clone(),
                            generation: Generation(1),
                            src: src.clone(),
                            dst: dst.clone(),
                            components: comps.clone(),
                        },
                    },
                    _ => return Err(bad("entity kind mismatch")),
                };
                changes.patches.push(patch);
            } else {
                for (&comp, value) in comps {
                    changes.patches.push(PatchOp::SetComponent {
                        scope: scope.clone(),
                        entity: id.clone(),
                        comp,
                        value: value.clone(),
                    });
                }
            }
            TransactionPipeline::index_rows(
                packs,
                &graph,
                &mut budget,
                entity,
                comps,
                snapshot.revision(),
                &mut changes.outbox,
            )?;
        }
        for (entity, gone) in &removed {
            if working.deleted.contains(entity) || working.created.contains_key(entity) {
                continue;
            }
            let (scope, id) = persistent_scope(entity)?;
            for &comp in gone {
                changes.patches.push(PatchOp::RemoveComponent {
                    scope: scope.clone(),
                    entity: id.clone(),
                    comp,
                });
            }
            tombstone_indexes(
                packs,
                scope,
                entity,
                snapshot.revision(),
                gone.iter().copied(),
                &mut changes.outbox,
            );
        }

        let receipt = Receipt {
            request_id: req.request_id,
            request_digest: digest,
            revision: snapshot.revision(),
            payload: Value::Map(BTreeMap::from([(
                "deleted_edges".into(),
                Value::List(deleted_edges.iter().cloned().map(Value::Ref).collect()),
            )])),
        };
        let revision = store.commit(&req.branch, req.expected_rev, changes, receipt)?;
        Ok(GraphEditResult {
            branch: req.branch,
            revision: revision.0,
            replayed: false,
            applied_ops: req.ops.len(),
            deleted_edges,
        })
    }
}
