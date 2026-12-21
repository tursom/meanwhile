//! Structural edits use the same transaction, snapshot and authorization as component edits.
use super::*;

// EntityRef carries no generation. Retire the identity in this branch's history
// so a surviving field or a delivered reference can never resolve to a new object.
pub(crate) fn retired_key(entity: &EntityRef) -> String {
    let digest = Sha256::digest(Value::Ref(entity.clone()).canonical_bytes());
    format!("retired/{}", hex::encode(digest))
}

impl Created {
    pub(super) fn put(
        &self,
        entity: &EntityRef,
        components: &BTreeMap<CompTypeId, Value>,
    ) -> ResultOf<PatchOp> {
        let (scope, id) = persistent(entity)?;
        Ok(match (id, self) {
            (EntityId::Node(id), Self::Node) => PatchOp::PutNode {
                scope: scope.clone(),
                node: Node {
                    id: id.clone(),
                    generation: Generation(1),
                    components: components.clone(),
                },
            },
            (EntityId::Edge(id), Self::Edge { src, dst }) => PatchOp::PutEdge {
                scope: scope.clone(),
                edge: Edge {
                    id: id.clone(),
                    generation: Generation(1),
                    src: src.clone(),
                    dst: dst.clone(),
                    components: components.clone(),
                },
            },
            _ => return Err(bad()),
        })
    }
}

impl TransactionPipeline {
    // An explicit ID collision and the presence of incident edges would otherwise
    // provide existence oracles. Never let a partial grant erase hidden fields.
    fn structural_access(&self, scope: &ScopeId) -> ResultOf<()> {
        let g = self.req.token.scope_grants.get(scope).ok_or_else(denied)?;
        if g.allowed_tags.is_some()
            || !g.hidden_comps.is_empty()
            || g.redacted_fields.values().any(|f| !f.is_empty())
        {
            return Err(denied());
        }
        Ok(())
    }

    pub(super) fn endpoint(
        &mut self,
        cx: &Execution<'_>,
        b: &Bindings,
        expr: ExprPlanId,
    ) -> ResultOf<NodeId> {
        let target = entity(self.value(cx, b, expr)?)?;
        let (scope, EntityId::Node(id)) = persistent(&target)? else {
            return Err(bad());
        };
        if scope != &b.scope {
            return Err(denied());
        }
        if !self.view(cx)?.visible(&target)? {
            return Err(missing());
        }
        Ok(id.clone())
    }

    pub(super) fn create(
        &mut self,
        cx: &Execution<'_>,
        b: &Bindings,
        key: ExprPlanId,
        kind: Created,
        initial: BTreeMap<CompTypeId, BTreeMap<String, ExprPlanId>>,
    ) -> ResultOf<EntityRef> {
        self.structural_access(&b.scope)?;
        let Value::Str(name) = self.value(cx, b, key)? else {
            return Err(bad());
        };
        if name.trim().is_empty() {
            return Err(bad());
        }
        self.budget.charge(BudgetKind::Nodes, 1)?;
        let id = match &kind {
            Created::Node => EntityId::Node(NodeId(name)),
            Created::Edge { src, dst } => {
                if initial.is_empty() {
                    return Err(bad());
                }
                self.budget
                    .charge(BudgetKind::Bytes, (src.0.len() + dst.0.len()) as u64)?;
                EntityId::Edge(EdgeId(name))
            }
        };
        let target = EntityRef::Persistent {
            scope: b.scope.clone(),
            id,
        };
        self.budget.charge(
            BudgetKind::Bytes,
            Value::Ref(target.clone()).canonical_bytes().len() as u64,
        )?;
        let exists = match persistent(&target)?.1 {
            EntityId::Node(id) => cx.snapshot.read_node_arc(&b.scope, id)?.is_some(),
            EntityId::Edge(id) => cx.snapshot.read_edge_arc(&b.scope, id)?.is_some(),
        };
        if exists
            || self.working.created.contains_key(&target)
            || cx.snapshot.read_audit(&retired_key(&target))?.is_some()
        {
            return Err(KernelError::new(
                ErrorCode::GuardRejected,
                "entity ID unavailable",
            ));
        }
        let mut components = BTreeMap::new();
        for (comp, fields) in initial {
            let schema = cx.packs.comp_schemas.get(&comp).ok_or_else(bad)?;
            if schema.ephemeral {
                return Err(KernelError::new(
                    ErrorCode::EphemeralWriteForbidden,
                    "read-only component",
                ));
            }
            let edits = self.fields(cx, b, fields)?;
            let (graph, meter) = self.metered_view(cx)?;
            let value = Self::merge_fields(comp, &graph, None, edits, meter)?;
            self.budget
                .charge(BudgetKind::Bytes, value.canonical_bytes().len() as u64)?;
            components.insert(comp, value);
        }
        if let Created::Edge { src, dst } = &kind {
            self.working.track_edge(&b.scope, &target, src, dst);
        }
        self.working.created.insert(target.clone(), kind);
        self.working.components.insert(target.clone(), components);
        Ok(target)
    }

    fn ensure_detached(
        &mut self,
        cx: &Execution<'_>,
        target: &EntityRef,
        scope: &ScopeId,
        id: &NodeId,
    ) -> ResultOf<()> {
        let attached = || KernelError::new(ErrorCode::GuardRejected, "delete incident edges first");
        if self.working.incident.get(target).is_some_and(|edges| {
            edges
                .iter()
                .any(|edge| !self.working.deleted.contains(edge))
        }) {
            return Err(attached());
        }
        for dir in [Direction::Incoming, Direction::Outgoing] {
            let mut page = 0;
            loop {
                let (entries, more) = cx.snapshot.scan_adj(scope, id, dir, None, page)?;
                self.budget
                    .charge(BudgetKind::Scans, entries.len() as u64)?;
                for entry in entries {
                    let edge = EntityRef::Persistent {
                        scope: scope.clone(),
                        id: EntityId::Edge(entry.edge_id),
                    };
                    if !self.working.deleted.contains(&edge) {
                        return Err(attached());
                    }
                }
                if !more {
                    break;
                }
                page = page.checked_add(1).ok_or_else(exhausted)?;
            }
        }
        Ok(())
    }

    pub(super) fn delete(
        &mut self,
        cx: &Execution<'_>,
        b: &Bindings,
        expr: ExprPlanId,
        edge: bool,
    ) -> ResultOf<()> {
        self.structural_access(&b.scope)?;
        let target = entity(self.value(cx, b, expr)?)?;
        let (scope, id) = persistent(&target)?;
        if scope != &b.scope || cx.engine.protected.contains(&target) {
            return Err(denied());
        }
        if matches!(id, EntityId::Edge(_)) != edge {
            return Err(bad());
        }
        if !self.view(cx)?.visible(&target)? {
            return Err(missing());
        }
        self.budget.charge(BudgetKind::Nodes, 1)?;
        self.budget.charge(
            BudgetKind::Bytes,
            Value::Ref(target.clone()).canonical_bytes().len() as u64,
        )?;
        if let EntityId::Node(id) = id {
            self.ensure_detached(cx, &target, scope, id)?;
        }
        if !self.working.created.contains_key(&target) {
            let (patch, components) = match id {
                EntityId::Node(id) => (
                    PatchOp::DeleteNode {
                        scope: scope.clone(),
                        id: id.clone(),
                    },
                    cx.snapshot
                        .read_node(scope, id)?
                        .ok_or_else(missing)?
                        .components,
                ),
                EntityId::Edge(id) => (
                    PatchOp::DeleteEdge {
                        scope: scope.clone(),
                        id: id.clone(),
                    },
                    cx.snapshot
                        .read_edge(scope, id)?
                        .ok_or_else(missing)?
                        .components,
                ),
            };
            self.changes.patches.push(patch);
            let indexes = cx
                .packs
                .indexes
                .iter()
                .map(|(name, spec)| (name, spec.target_component))
                .chain(
                    cx.packs
                        .search_indexes
                        .iter()
                        .map(|(name, spec)| (name, spec.target_component)),
                );
            for (name, comp) in indexes {
                if components.contains_key(&comp) {
                    self.changes.outbox.push(OutboxEntry {
                        outbox_seq: 0,
                        revision: cx.snapshot.revision(),
                        scope: scope.clone(),
                        kind: "index_tombstone".into(),
                        entity: Some(target.clone()),
                        payload: Value::Map(Fields::from([(
                            "index".into(),
                            Value::Str(name.clone()),
                        )])),
                    });
                }
            }
        }
        self.changes.patches.push(PatchOp::PutAudit {
            key: retired_key(&target),
            value: Value::Bool(true),
        });
        self.working.components.remove(&target);
        self.working.deleted.insert(target);
        Ok(())
    }
}
