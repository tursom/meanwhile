//! Unbounded scalar sources. Never use a capped graph result or an ordered
//! index (which may be filtered or stale within the current transaction).
use super::*;
use meanwhile_blueprint::TargetKind;

type Visitor<'a> = dyn FnMut(&EntityRef) -> Result<bool, KernelError> + 'a;

impl View<'_> {
    pub(crate) fn visit_collection(
        &self,
        source: Option<(EntityRef, Direction)>,
        comp: CompTypeId,
        overlays_complete: bool,
        visit: &mut Visitor<'_>,
    ) -> Result<(), KernelError> {
        let invalid = || KernelError::new(ErrorCode::SchemaInvalid, "invalid collection source");
        let schema = self
            .inner
            .packs
            .comp_schemas
            .get(&comp)
            .ok_or_else(invalid)?;
        if schema.ephemeral && !overlays_complete {
            return Err(KernelError::new(
                ErrorCode::GuardRejected,
                "incomplete overlay collection",
            ));
        }
        let Some((seed, dir)) = source else {
            if schema.target == TargetKind::Edge {
                return Err(invalid());
            }
            return self.visit_nodes(comp, schema.ephemeral, visit);
        };
        if schema.target == TargetKind::Node || !schema.edge_index {
            return Err(invalid());
        }
        if self.readable_node(&seed)?.is_none() {
            return Err(crate::missing());
        }
        let filter = EdgeFilter {
            primary_comp: Some(comp),
            ..Default::default()
        };
        // Deduplicate by edge identity, not by peer. Use the actual endpoints
        // for Both, self-loops and overlay anchors with matching local IDs.
        match self.try_adjacent(&seed, dir, &filter, |edge| {
            let peer = if edge.src == seed {
                &edge.dst
            } else {
                &edge.src
            };
            if visit(peer)? {
                Err(None)
            } else {
                Ok(())
            }
        }) {
            Ok(_) | Err(None) => Ok(()),
            Err(Some(error)) => Err(error),
        }
    }

    fn visit_nodes(
        &self,
        comp: CompTypeId,
        ephemeral: bool,
        visit: &mut Visitor<'_>,
    ) -> Result<(), KernelError> {
        let mut candidate = |id: &EntityRef| {
            if self.readable_node(id)?.is_some_and(|(node, g)| {
                !g.hidden_comps.contains(&comp) && node.components.contains_key(&comp)
            }) {
                visit(id)
            } else {
                Ok(false)
            }
        };
        // Ephemeral components can only exist on mounted overlays. Their map
        // is already ordered by (overlay, entity ID), independent of mount order.
        if ephemeral {
            for id in self.inner.overlays.nodes.keys() {
                if candidate(id)? {
                    break;
                }
            }
            return Ok(());
        }

        let working = self.inner.working;
        // Merge the two sorted streams so a new node occupies the same slot
        // before and after commit (important for floating-point reductions).
        for (scope, grant) in &self.inner.token.scope_grants {
            if !grant.perms.contains(&ActionPerm::Read) || grant.hidden_comps.contains(&comp) {
                continue;
            }
            let in_scope = |id: &EntityRef| matches!(id, EntityRef::Persistent { scope: owner, .. } if owner == scope);
            let first = persistent_node(scope, &NodeId(String::new()));
            let mut created = working
                .created
                .range(first..)
                .map(|(id, _)| id)
                .take_while(|id| in_scope(id) && matches!(entity_id(id), EntityId::Node(_)))
                .peekable();
            // Snapshot's visitor only supports error exits. Use a local
            // flag, never an error code, to distinguish a requested stop.
            let mut stopped = false;
            let mut emit = |entity: &EntityRef| {
                if candidate(entity)? {
                    stopped = true;
                    return Err(KernelError::new(
                        ErrorCode::InternalError,
                        "collection stop",
                    ));
                }
                Ok(())
            };
            let snapshot = self.inner.snapshot;
            let result = snapshot.visit_scope_entities(scope, &mut |id, stored, _| {
                if !in_scope(id) {
                    return Err(KernelError::new(
                        ErrorCode::StorageCorrupt,
                        "invalid scope entry",
                    ));
                }
                if !matches!(entity_id(id), EntityId::Node(_)) {
                    return Ok(());
                }
                while let Some(new) = created.next_if(|new| *new < id) {
                    emit(new)?;
                }
                // Stored membership is only a negative prefilter. Attachments,
                // tag edits and deletions are resolved by the merged reader.
                if stored.contains_key(&comp)
                    || working
                        .components
                        .get(id)
                        .is_some_and(|c| c.contains_key(&comp))
                {
                    emit(id)?;
                }
                Ok(())
            });
            if stopped {
                return Ok(());
            }
            result?;
            for new in created {
                if candidate(new)? {
                    return Ok(());
                }
            }
        }
        Ok(())
    }
}
