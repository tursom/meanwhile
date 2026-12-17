use super::*;
use crate::OverlayChunk;
use meanwhile_blueprint::{ExprOp, GraphOpSpec, SlotRef};
use meanwhile_compute::GraphView;
use meanwhile_model::EntityId;

type Key = (ScopeId, String);

// Pre-mounted batches have no locator field. Match a visible anchor back to
// its source or an explicitly named local node, never just the scope.
#[derive(Default)]
struct Mounted {
    anchors: BTreeSet<EntityRef>,
    named: BTreeSet<Key>,
}

impl Mounted {
    fn inspect(cx: &Context<'_>, required: &[String]) -> Result<Self, KernelError> {
        let mut mounted = Self::default();
        for batch in cx.overlays {
            let mut components = BTreeSet::new();
            let mut names = Vec::new();
            let mut sources = Vec::new();
            let local = |id| EntityRef::Ephemeral {
                overlay: batch.overlay_id,
                id,
            };
            for node in &batch.nodes {
                if let Some(node) = cx.view.node(local(EntityId::Node(node.id.clone())))? {
                    names.push((batch.authority_scope.clone(), node.id.0));
                    components.extend(node.components.into_keys());
                }
            }
            for edge in &batch.edges {
                if let Some(edge) = cx.view.edge(local(EntityId::Edge(edge.id.clone())))? {
                    components.extend(edge.components.into_keys());
                }
            }
            for anchor in &batch.anchor_edges {
                if let Some(edge) = cx
                    .view
                    .edge(local(EntityId::Edge(anchor.edge.id.clone())))?
                {
                    components.extend(edge.components.into_keys());
                    for endpoint in [&anchor.src_ref, &anchor.dst_ref] {
                        if matches!(endpoint, EntityRef::Persistent { scope, .. } if scope == &batch.authority_scope)
                        {
                            sources.push(endpoint.clone());
                        }
                    }
                }
            }
            if required.iter().all(|name| {
                cx.packs
                    .comp_by_name
                    .get(name)
                    .is_some_and(|id| components.contains(id))
            }) {
                mounted.anchors.extend(sources);
                mounted.named.extend(names);
            }
        }
        Ok(mounted)
    }
}

#[derive(Default)]
struct Wave {
    wanted: BTreeSet<Key>,
    mounted: Mounted,
}

impl Wave {
    fn add(
        &mut self,
        scope: &ScopeId,
        source: Option<&EntityRef>,
        value: Value,
    ) -> Result<(), KernelError> {
        let values = match value {
            Value::Null => return Ok(()),
            Value::List(items) => items,
            value => vec![value],
        };
        let anchored =
            values.len() == 1 && source.is_some_and(|entity| self.mounted.anchors.contains(entity));
        for value in values {
            let Value::Str(locator) = value else {
                return Err(invalid("expected overlay locator"));
            };
            if locator.is_empty() {
                continue;
            }
            let key = (scope.clone(), locator);
            if anchored {
                // One locator may be shared by several upstream rows. Its
                // visible anchor can occur before or after an unanchored row.
                self.wanted.remove(&key);
                self.mounted.named.insert(key);
            } else if !self.mounted.named.contains(&key) {
                self.wanted.insert(key);
            }
        }
        Ok(())
    }

    fn requests(self, cursor: &Cursor, required: &[String]) -> Vec<OverlayRequest> {
        self.wanted
            .into_iter()
            .filter(|key| !cursor.resolved.contains(key))
            .map(|(authority_scope, evidence_ref)| OverlayRequest {
                authority_scope,
                evidence_ref,
                required_comps: required.to_vec(),
            })
            .collect()
    }
}

impl Cursor {
    pub(super) fn expand(
        &mut self,
        cx: &Context<'_>,
        expr: ExprPlanId,
        required: &[String],
    ) -> Result<Option<Wait>, KernelError> {
        let mut wave = Wave {
            wanted: BTreeSet::new(),
            mounted: Mounted::inspect(cx, required)?,
        };
        if let Some(rows) = &self.rows {
            for row in rows {
                if let Some(scope) = cx.view.scope(&row.0) {
                    let value = cx.value(&mut self.budget, expr, Some(row))?;
                    wave.add(&scope, Some(&row.0), value)?;
                }
            }
        } else {
            // A parameter-only expression may refer to an entity even when
            // the reader has several grants. Never choose an arbitrary grant.
            let plan = cx
                .packs
                .expr_plans
                .get(expr as usize)
                .ok_or_else(|| invalid("unknown locator plan"))?;
            let mut sources: BTreeSet<_> = plan
                .ops
                .iter()
                .filter_map(|op| {
                    let ExprOp::LoadSlot(_, SlotRef::Param(i)) = op else {
                        return None;
                    };
                    let Value::Ref(entity) = cx.params.get(usize::from(*i))? else {
                        return None;
                    };
                    Some(entity)
                })
                .collect();
            if sources.is_empty() {
                // The locator may itself be a string parameter, with the
                // anchor supplied independently for the following GraphOp.
                sources.extend(cx.params.iter().filter_map(|v| match v {
                    Value::Ref(entity) => Some(entity),
                    _ => None,
                }));
            }
            let scopes: BTreeSet<_> = if sources.is_empty() {
                cx.view.scopes().into_iter().collect()
            } else {
                sources
                    .iter()
                    .filter_map(|entity| cx.view.scope(entity))
                    .collect()
            };
            if scopes.len() > 1 {
                return Err(invalid("ambiguous overlay scope"));
            }
            if let Some(scope) = scopes.first() {
                let value = cx.value(&mut self.budget, expr, None)?;
                let source = sources.first().copied().filter(|_| sources.len() == 1);
                wave.add(scope, source, value)?;
            }
        }
        let requests = wave.requests(self, required);
        for request in &requests {
            self.budget
                .charge(BudgetKind::Bytes, request.evidence_ref.len() as u64)?;
        }
        Ok((!requests.is_empty()).then_some(Wait::Overlay {
            requests,
            replay: None,
        }))
    }

    pub(super) fn traversal_requests(
        &self,
        cx: &Context<'_>,
        spec: &GraphOpSpec,
        pending: Vec<String>,
    ) -> Result<Vec<OverlayRequest>, KernelError> {
        let GraphOpSpec::Traverse {
            overlay_ref_comp: Some((comp, field)),
            ..
        } = spec
        else {
            return Err(invalid("unexpected graph locator"));
        };
        // Compute returns distinct strings without origin metadata. Recover
        // the authorities only from the redacted rows that emitted them.
        let mut wave = Wave {
            wanted: BTreeSet::new(),
            mounted: Mounted::inspect(cx, &[])?,
        };
        for (entity, _) in self.rows.iter().flatten() {
            let Some(scope) = cx.view.scope(entity) else {
                continue;
            };
            if let Some(Value::Map(mut fields)) = cx.view.component(entity.clone(), *comp)? {
                if let Some(value) = fields.remove(field) {
                    wave.add(&scope, Some(entity), value)?;
                }
            }
        }
        let pending: BTreeSet<_> = pending.into_iter().collect();
        wave.wanted.retain(|(_, key)| pending.contains(key));
        Ok(wave.requests(self, &[]))
    }

    pub(super) fn accept_overlays(
        &mut self,
        packs: &CompiledPackSet,
        requests: Vec<OverlayRequest>,
        chunks: Vec<OverlayChunk>,
        existing: &[EphemeralBatch],
    ) -> Result<Vec<EphemeralBatch>, KernelError> {
        if requests.len() != chunks.len() {
            return Err(bad_reply());
        }
        let mut expected = BTreeMap::<String, BTreeMap<ScopeId, Vec<String>>>::new();
        for request in requests {
            self.resolved.insert((
                request.authority_scope.clone(),
                request.evidence_ref.clone(),
            ));
            expected
                .entry(request.evidence_ref)
                .or_default()
                .insert(request.authority_scope, request.required_comps);
        }
        let mut ids: BTreeSet<_> = existing.iter().map(|batch| batch.overlay_id).collect();
        let mut loaded = Vec::new();
        let mut missing = Vec::new();
        for chunk in chunks {
            match chunk {
                OverlayChunk::Loaded {
                    evidence_ref,
                    batch,
                } => {
                    let required = expected
                        .get_mut(&evidence_ref)
                        .and_then(|scopes| scopes.remove(&batch.authority_scope))
                        .ok_or_else(bad_reply)?;
                    if !ids.insert(batch.overlay_id) {
                        return Err(bad_reply());
                    }
                    let present: BTreeSet<_> = batch
                        .nodes
                        .iter()
                        .flat_map(|node| node.components.keys())
                        .chain(
                            batch
                                .edges
                                .iter()
                                .chain(batch.anchor_edges.iter().map(|a| &a.edge))
                                .flat_map(|edge| edge.components.keys()),
                        )
                        .copied()
                        .collect();
                    if required.iter().any(|name| {
                        !packs
                            .comp_by_name
                            .get(name)
                            .is_some_and(|id| present.contains(id))
                    }) {
                        self.complete = false;
                    }
                    loaded.push(batch);
                }
                OverlayChunk::Unavailable { evidence_ref, .. } => missing.push(evidence_ref),
            }
        }
        // Unavailable lacks a scope. Match it only after every scoped reply,
        // so equal locators from different scopes work in either chunk order.
        for key in missing {
            expected
                .get_mut(&key)
                .and_then(BTreeMap::pop_first)
                .ok_or_else(bad_reply)?;
            self.complete = false;
        }
        loaded.sort_unstable_by_key(|batch| batch.overlay_id);
        Ok(loaded)
    }
}
