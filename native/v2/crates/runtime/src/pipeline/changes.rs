use super::*;

// The step scheduler and final publication must evaluate membership and
// form keys identically, including removal of a previously matching row.
pub(super) fn ordered_key(
    packs: &CompiledPackSet,
    graph: &View<'_>,
    budget: &mut BudgetMeter,
    spec: &meanwhile_blueprint::CompiledIndexSpec,
    entity: &EntityRef,
    fields: &Fields,
) -> ResultOf<Option<Vec<Value>>> {
    if let Some(expr) = spec.filter_expr {
        crate::eval::reject_collections(packs.expr_plans.get(expr as usize).ok_or_else(bad)?)?;
        if eval(packs, graph, budget, expr, &[], &[], Some(entity), None)? != Value::Bool(true) {
            return Ok(None);
        }
    }
    spec.order_by
        .iter()
        .filter(|k| *k != "entity_id")
        .map(|k| fields.get(k).cloned().ok_or_else(bad))
        .collect::<ResultOf<_>>()
        .map(Some)
}

// Both normal commits and blueprint rebuilds preserve field and list order.
// Analysis happens only after the reader has filtered the visible documents.
pub(crate) fn search_document(
    spec: &meanwhile_blueprint::CompiledSearchSpec,
    fields: &Fields,
) -> (&'static str, Value) {
    let mut parts = Vec::new();
    for key in &spec.fields {
        match fields.get(key) {
            Some(Value::Str(s)) => parts.push(s.as_str()),
            Some(Value::List(items)) => {
                for item in items {
                    if let Value::Str(s) = item {
                        parts.push(s.as_str());
                    }
                }
            }
            _ => {}
        }
    }
    ("document", Value::Str(parts.join(" ")))
}

pub(super) fn request_digest(req: &ApplyRequest, pack_digest: Hash32) -> Hash32 {
    // Bind replay to this authority, branch and locked program. Command maps
    // are ordered, and numeric values use the same normal form as the store.
    let mut h = Sha256::new();
    h.update(pack_digest.0);
    h.update(req.expected_rev.0.to_be_bytes());
    for text in [
        &req.branch,
        &req.batch.request_id,
        &format!("{:?}", req.token),
        &format!("{:?}", req.batch.budget),
        &format!("{:?}", req.batch.overlays),
    ] {
        h.update(Value::Str(text.clone()).canonical_bytes());
    }
    for call in &req.batch.commands {
        h.update(Value::Str(call.action.clone()).canonical_bytes());
        h.update(Value::Str(call.scope.0.clone()).canonical_bytes());
        h.update(Value::Map(call.args.clone()).canonical_bytes());
    }
    Hash32(h.finalize().into())
}

pub(super) fn replay(
    store: &dyn WorldStore,
    packs: &CompiledPackSet,
    req: &ApplyRequest,
    digest: Hash32,
    receipt: Receipt,
) -> ResultOf<ApplyOutcome> {
    if digest != receipt.request_digest
        && !super::migration::matches_receipt(store, packs, req, &receipt)?
    {
        return Err(KernelError::new(
            ErrorCode::IdempotencyConflict,
            "request ID reused",
        ));
    }
    let revision = receipt.revision;
    let snapshot = store.open_snapshot(&req.branch, Some(revision))?;
    let corrupt = || KernelError::new(ErrorCode::StorageCorrupt, "invalid receipt");
    let Value::List(items) = receipt.payload else {
        return Err(corrupt());
    };
    let [data, Value::List(records)] = items.as_slice() else {
        return Err(corrupt());
    };
    Ok(ApplyOutcome::Committed {
        revision,
        view_version: view_version(snapshot.as_ref(), &req.token)?,
        replayed: true,
        deliveries: records
            .iter()
            .map(|v| delivery::decode(v, revision))
            .collect::<ResultOf<_>>()?,
        view_data: data.clone(),
    })
}

impl TransactionPipeline {
    pub(super) fn patch(
        &mut self,
        cx: &Execution<'_>,
        b: &Bindings,
        e: &EntityRef,
        comp: CompTypeId,
        edits: Fields,
    ) -> ResultOf<()> {
        let (scope, id) = persistent(e)?;
        let schema = cx.packs.comp_schemas.get(&comp).ok_or_else(bad)?;
        if schema.ephemeral {
            return Err(KernelError::new(
                ErrorCode::EphemeralWriteForbidden,
                "read-only component",
            ));
        }
        if *scope != b.scope {
            return Err(denied());
        }
        let grant = self.req.token.scope_grants.get(scope).ok_or_else(denied)?;
        if grant.hidden_comps.contains(&comp)
            || grant
                .redacted_fields
                .get(&comp)
                .is_some_and(|s| !s.is_empty())
        {
            return Err(denied());
        }
        let graph = view(
            cx.snapshot,
            cx.packs,
            &self.req.token,
            &self.working,
            &self.req.batch.overlays,
        )?;
        if !graph.visible(e)? {
            return Err(missing());
        }
        // SetComponent replaces the entire value. Only after checking access to
        // the target, merge edits into its full transaction-local or stored value.
        let mut new_membership = None;
        let current = match self.working.components.get(e).and_then(|m| m.get(&comp)) {
            Some(value) => Some(value.clone()),
            None if self.working.created.contains_key(e) => None,
            None => match id {
                EntityId::Node(id) => cx
                    .snapshot
                    .read_node(scope, id)?
                    .ok_or_else(missing)?
                    .components
                    .remove(&comp),
                EntityId::Edge(id) => {
                    let mut edge = cx.snapshot.read_edge(scope, id)?.ok_or_else(missing)?;
                    let value = edge.components.remove(&comp);
                    if value.is_none() && schema.edge_index {
                        new_membership = Some((edge.src, edge.dst));
                    }
                    value
                }
            },
        };
        // 仅静态 SetField 可以产生点分路径。完成授权后，在事务内的最新值上修改，
        // 将完整根字段送回普通合并入口，保留其余子字段并重新校验所有约束和引用。
        let edits = if edits.len() == 1 && edits.keys().next().unwrap().contains('.') {
            let (path, value) = edits.into_iter().next().unwrap();
            let (root, tail) = path.split_once('.').unwrap();
            let Some(Value::Map(fields)) = &current else {
                return Err(missing());
            };
            let mut updated = fields.get(root).ok_or_else(missing)?.clone();
            let mut cursor = &mut updated;
            for key in tail.split('.') {
                let Value::Map(children) = cursor else {
                    return Err(bad());
                };
                cursor = children.get_mut(key).ok_or_else(missing)?;
            }
            *cursor = value;
            Fields::from([(root.to_owned(), updated)])
        } else {
            edits
        };
        let value = Self::merge_fields(comp, &graph, current, edits, &mut self.budget)?;
        if let Some((src, dst)) = new_membership {
            self.working.track_edge(scope, e, &src, &dst);
        }
        self.working
            .components
            .entry(e.clone())
            .or_default()
            .insert(comp, value);
        // Recheck visibility after tag edits and bill only the visible fields.
        let visible = self
            .view(cx)?
            .component(e.clone(), comp)?
            .ok_or_else(denied)?;
        self.budget
            .charge(BudgetKind::Bytes, visible.canonical_bytes().len() as u64)?;
        Ok(())
    }

    pub(crate) fn merge_fields(
        comp: CompTypeId,
        graph: &View<'_>,
        current: Option<Value>,
        edits: Fields,
        budget: &mut BudgetMeter,
    ) -> ResultOf<Value> {
        let schema = graph.packs().comp_schemas.get(&comp).ok_or_else(bad)?;
        let mut fields = match current {
            Some(Value::Map(m)) => m,
            None => {
                let mut defaults = Fields::new();
                for (key, field) in &schema.fields {
                    if let Some(value) = field.default_literal()? {
                        defaults.insert(key.clone(), value);
                    }
                }
                defaults
            }
            _ => return Err(bad()),
        };
        for (key, val) in edits {
            no_overlay(&val)?;
            let spec = schema.fields.get(&key).ok_or_else(bad)?;
            graph.validate(&val, &spec.ty)?;
            if !spec.in_bounds(&val) {
                return Err(bad());
            }
            fields.insert(key, val);
        }
        if fields.keys().ne(schema.fields.keys()) {
            return Err(bad());
        }
        // 按整次写入检查，不让 patch 中多个相互依赖字段的顺序影响结果。
        let candidate = Value::Map(fields);
        crate::check_component(graph.packs(), comp, &candidate, budget)?;
        Ok(candidate)
    }
    pub(super) fn transfer(
        &mut self,
        cx: &Execution<'_>,
        b: &Bindings,
        [a, z]: [EntityRef; 2],
        comp: CompTypeId,
        field: String,
        amount: Value,
    ) -> ResultOf<()> {
        let graph = self.view(cx)?;
        let get = |e| {
            let Some(Value::Map(mut fields)) = graph.component(e, comp)? else {
                return Err(missing());
            };
            fields.remove(&field).ok_or_else(missing)
        };
        let (src, dst) = (get(a.clone())?, get(z.clone())?);
        if a == z || src < amount {
            return Err(bad());
        }
        let debit = match &amount {
            Value::Int(n) if *n >= 0 => Value::Int(-n),
            Value::Float(n) if n.get() >= 0.0 => {
                Value::Float(FiniteF64::new(-n.get()).ok_or_else(bad)?)
            }
            Value::Rational(n) if n >= &Default::default() => Value::Rational(-n),
            Value::Decimal(n) if n.coeff >= Default::default() => Value::Decimal(Decimal40 {
                coeff: -&n.coeff,
                scale: n.scale,
            }),
            _ => return Err(bad()),
        };
        let from = meanwhile_vm::add(&src, &debit)?;
        let to = meanwhile_vm::add(&dst, &amount)?;
        // Reject transfers that would silently lose precision on either leg.
        if meanwhile_vm::add(&from, &amount)? != src || meanwhile_vm::add(&to, &debit)? != dst {
            return Err(bad());
        }
        // A tiny amount can round away on both the forward and reverse add.
        if let (
            Value::Float(src),
            Value::Float(dst),
            Value::Float(n),
            Value::Float(from),
            Value::Float(to),
        ) = (&src, &dst, &amount, &from, &to)
        {
            if src.get() - from.get() != n.get() || to.get() - dst.get() != n.get() {
                return Err(bad());
            }
        }
        self.patch(cx, b, &a, comp, Fields::from([(field.clone(), from)]))?;
        self.patch(cx, b, &z, comp, Fields::from([(field, to)]))
    }
    fn materialize(&mut self, cx: &Execution<'_>) -> ResultOf<()> {
        let graph = view(
            cx.snapshot,
            cx.packs,
            &self.req.token,
            &self.working,
            &self.req.batch.overlays,
        )?;
        for (entity, changes) in &self.working.components {
            let (scope, id) = persistent(entity)?;
            if let Some(created) = self.working.created.get(entity) {
                self.changes.patches.push(created.put(entity, changes)?);
            } else {
                for (&comp, value) in changes {
                    self.changes.patches.push(PatchOp::SetComponent {
                        scope: scope.clone(),
                        entity: id.clone(),
                        comp,
                        value: value.clone(),
                    });
                }
            }
            Self::index_rows(
                cx.packs,
                &graph,
                &mut self.budget,
                entity,
                changes,
                cx.snapshot.revision(),
                &mut self.changes.outbox,
            )?;
        }
        Ok(())
    }
    pub(crate) fn index_rows(
        packs: &CompiledPackSet,
        graph: &View<'_>,
        budget: &mut BudgetMeter,
        entity: &EntityRef,
        changes: &BTreeMap<CompTypeId, Value>,
        revision: Revision,
        outbox: &mut Vec<OutboxEntry>,
    ) -> ResultOf<()> {
        let (scope, _) = persistent(entity)?;
        for (&comp, value) in changes {
            let Value::Map(fields) = value else {
                return Err(bad());
            };
            let mut index = |name: &str, row: Option<(&str, Value)>| {
                let mut map = Fields::from([("index".into(), Value::Str(name.into()))]);
                let kind = if let Some((k, v)) = row {
                    map.insert(k.into(), v);
                    "index_upsert"
                } else {
                    "index_tombstone"
                };
                outbox.push(OutboxEntry {
                    outbox_seq: 0,
                    revision,
                    scope: scope.clone(),
                    kind: kind.into(),
                    entity: Some(entity.clone()),
                    payload: Value::Map(map),
                });
            };
            for (name, spec) in &packs.indexes {
                if spec.target_component != comp {
                    continue;
                }
                let key = ordered_key(packs, graph, budget, spec, entity, fields)?;
                index(name, key.map(|k| ("key", Value::List(k))));
            }
            for (name, spec) in &packs.search_indexes {
                if spec.target_component != comp {
                    continue;
                }
                index(name, Some(search_document(spec, fields)));
            }
        }
        Ok(())
    }
    pub(super) fn finish(
        mut self,
        store: &dyn WorldStore,
        cx: &Execution<'_>,
    ) -> ResultOf<ApplyOutcome> {
        self.materialize(cx)?;
        let view_data = Value::Map(self.replies);
        no_overlay(&view_data)?;
        let revision = if self.req.batch.preview {
            self.changes.validate(cx.snapshot, cx.packs)?;
            cx.snapshot.revision()
        } else {
            let receipt = Receipt {
                request_id: self.req.batch.request_id,
                request_digest: self.digest,
                revision: cx.snapshot.revision(),
                payload: Value::List(vec![
                    view_data.clone(),
                    Value::List(self.deliveries.iter().map(delivery::encode).collect()),
                ]),
            };
            store.commit(
                &self.req.branch,
                self.req.expected_rev,
                self.changes,
                receipt,
            )?
        };
        for delivery in &mut self.deliveries {
            delivery.at_rev = revision;
        }
        let snapshot = store.open_snapshot(&self.req.branch, Some(revision))?;
        Ok(ApplyOutcome::Committed {
            revision,
            view_version: view_version(snapshot.as_ref(), &self.req.token)?,
            replayed: false,
            deliveries: self.deliveries,
            view_data,
        })
    }
}
