use super::*;
use crate::migration::{Rows, RECEIPT_LOCK};

fn entries<K: Content + Ord, V: Content>(map: &Hamt<K, V>) -> impl Iterator<Item = (&K, &V)> {
    let mut leaves = vec![];
    map.leaves(&mut leaves);
    leaves.into_iter().flatten()
}

impl Root {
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
        if root.audit.contains_key(RECEIPT_LOCK) {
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
