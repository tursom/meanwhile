use super::*;
use crate::OutboxEntry;
use meanwhile_blueprint::TargetKind;
use std::collections::btree_map::Entry;

type Schemas = BTreeMap<CompTypeId, CompiledCompSchema>;
type Components = BTreeMap<CompTypeId, Value>;

impl ScopedChangeSet {
    /// Check a draft against its pinned snapshot and locked program. Discard the
    /// prepared writes without allocating a revision or publishing a receipt.
    pub fn validate(
        self,
        snapshot: &dyn Snapshot,
        packs: &CompiledPackSet,
    ) -> Result<(), KernelError> {
        prepare(snapshot, &packs.comp_schemas, self.patches)?;
        for entry in &self.outbox {
            checked_update(entry)?;
        }
        Ok(())
    }
}

pub(super) fn checked_update(entry: &OutboxEntry) -> Result<Option<Update<'_>>, KernelError> {
    persistent(&entry.payload)?;
    if matches!(entry.entity, Some(EntityRef::Ephemeral { .. })) {
        return Err(ephemeral());
    }
    Update::parse(entry)
}

// An absent key is untouched. A present None is a deletion and must never
// fall back to the snapshot on a subsequent edit in this batch.
type Writes<K, V> = BTreeMap<(ScopeId, K), Option<V>>;

#[derive(Default)]
pub(super) struct Prepared {
    pub nodes: Writes<NodeId, Node>,
    pub edges: Writes<EdgeId, Edge>,
    pub audit: Vec<(String, Value)>,
    pub deliveries: Vec<DeliveryRecord>,
}

fn current<K: Ord, V>(
    writes: &mut Writes<K, V>,
    scope: ScopeId,
    id: K,
    read: impl FnOnce(&ScopeId, &K) -> Result<Option<V>, KernelError>,
) -> Result<&mut Option<V>, KernelError> {
    match writes.entry((scope, id)) {
        Entry::Occupied(e) => Ok(e.into_mut()),
        Entry::Vacant(e) => {
            let (scope, id) = e.key();
            let value = read(scope, id)?;
            Ok(e.insert(value))
        }
    }
}

pub(super) fn prepare(
    snapshot: &dyn Snapshot,
    schemas: &Schemas,
    patches: Vec<PatchOp>,
) -> Result<Prepared, KernelError> {
    let mut writes = Prepared::default();
    for patch in patches {
        match patch {
            PatchOp::PutNode { scope, node } => {
                for (id, value) in &node.components {
                    check_write(schemas, *id, value, false)?;
                }
                writes.nodes.insert((scope, node.id.clone()), Some(node));
            }
            PatchOp::PutEdge { scope, edge } => {
                if edge.components.is_empty() {
                    return Err(invalid("edge requires a component"));
                }
                for (id, value) in &edge.components {
                    check_write(schemas, *id, value, true)?;
                }
                writes.edges.insert((scope, edge.id.clone()), Some(edge));
            }
            PatchOp::DeleteNode { scope, id } => {
                let nodes = &mut writes.nodes;
                let slot = current(nodes, scope, id, |s, k| snapshot.read_node(s, k))?;
                slot.take().ok_or_else(missing)?;
            }
            PatchOp::DeleteEdge { scope, id } => {
                let edges = &mut writes.edges;
                let slot = current(edges, scope, id, |s, k| snapshot.read_edge(s, k))?;
                slot.take().ok_or_else(missing)?;
            }
            PatchOp::SetComponent {
                scope,
                entity,
                comp,
                value,
            } => {
                let edge = matches!(entity, EntityId::Edge(_));
                let components = writes.components(snapshot, scope, entity)?;
                check_write(schemas, comp, &value, edge)?;
                components.insert(comp, value);
            }
            PatchOp::RemoveComponent {
                scope,
                entity,
                comp,
            } => {
                let edge = matches!(entity, EntityId::Edge(_));
                let components = writes.components(snapshot, scope, entity)?;
                components.remove(&comp).ok_or_else(missing)?;
                if edge && components.is_empty() {
                    return Err(invalid("edge requires a component"));
                }
            }
            PatchOp::PutAudit { key, value } => {
                persistent(&value)?;
                writes.audit.push((key, value));
            }
            PatchOp::AppendInbox { scope, delivery } => {
                if scope != delivery.target_scope {
                    return Err(invalid("delivery target mismatch"));
                }
                persistent(&delivery.payload)?;
                writes.deliveries.push(delivery);
            }
        }
    }

    // Dependencies constrain surviving entities, including unchanged components
    // whose prerequisites may have been removed. Patch order only decides values.
    for node in writes.nodes.values().flatten() {
        check_dependencies(schemas, &node.components)?;
    }
    for edge in writes.edges.values().flatten() {
        check_dependencies(schemas, &edge.components)?;
    }
    Ok(writes)
}

impl Prepared {
    fn components(
        &mut self,
        snapshot: &dyn Snapshot,
        scope: ScopeId,
        entity: EntityId,
    ) -> Result<&mut Components, KernelError> {
        match entity {
            EntityId::Node(id) => {
                current(&mut self.nodes, scope, id, |s, k| snapshot.read_node(s, k))?
                    .as_mut()
                    .map(|n| &mut n.components)
            }
            EntityId::Edge(id) => {
                current(&mut self.edges, scope, id, |s, k| snapshot.read_edge(s, k))?
                    .as_mut()
                    .map(|e| &mut e.components)
            }
        }
        .ok_or_else(missing)
    }
}

// A later overwrite or deletion must not mask a forbidden write.
fn check_write(
    schemas: &Schemas,
    id: CompTypeId,
    value: &Value,
    edge: bool,
) -> Result<(), KernelError> {
    persistent(value)?;
    if let Some(schema) = schemas.get(&id) {
        if schema.ephemeral {
            return Err(ephemeral());
        }
        if matches!(
            (&schema.target, edge),
            (TargetKind::Node, true) | (TargetKind::Edge, false)
        ) {
            return Err(invalid("component target mismatch"));
        }
    }
    Ok(())
}

fn check_dependencies(schemas: &Schemas, components: &Components) -> Result<(), KernelError> {
    for id in components.keys() {
        if let Some(schema) = schemas.get(id) {
            if !schema.requires.iter().all(|c| components.contains_key(c)) {
                return Err(invalid("missing required component"));
            }
        }
    }
    Ok(())
}
