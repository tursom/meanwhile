use super::*;
use meanwhile_index::IndexPageReader;

struct StepIndex<'a> {
    base: &'a dyn IndexPageReader,
    changed: BTreeMap<EntityRef, Option<Vec<Value>>>,
}
impl IndexPageReader for StepIndex<'_> {
    fn read_ordered_entries(
        &self,
        scope: &ScopeId,
        name: &str,
        prefix: &[Value],
    ) -> ResultOf<Vec<IndexHit>> {
        let mut hits = self.base.read_ordered_entries(scope, name, prefix)?;
        hits.retain(|h| !self.changed.contains_key(&h.entity));
        for (entity, key) in &self.changed {
            if let Some(key) = key.as_ref().filter(|key| key.starts_with(prefix)) {
                hits.push(IndexHit {
                    entity: entity.clone(),
                    sort_key: key.clone(),
                });
            }
        }
        Ok(hits)
    }
    fn read_search_postings(
        &self,
        scope: &ScopeId,
        name: &str,
        term: &str,
    ) -> ResultOf<Vec<(EntityRef, u32)>> {
        self.base.read_search_postings(scope, name, term)
    }
}

pub(super) struct Step {
    pub clock: EntityRef,
    pub target: i64,
    pub index: String,
    pub component: CompTypeId,
    pub field: String,
    pub remaining: u32,
    pub hook: Option<String>,
    pub body: Vec<Stmt>,
}
impl TransactionPipeline {
    pub(super) fn reduce(
        &mut self,
        cx: &Execution<'_>,
        name: &str,
        params: Vec<Value>,
        reducer: &str,
    ) -> ResultOf<Value> {
        let hooks = cx.packs.extension_hooks.get(name).ok_or_else(bad)?;
        let graph = view(
            cx.snapshot,
            cx.packs,
            &self.req.token,
            &self.working,
            &self.req.batch.overlays,
        )?;
        let mut values = vec![];
        for hook in hooks {
            let v = eval(
                cx.packs,
                &graph,
                &mut self.budget,
                hook.expr,
                &params,
                &[],
                None,
                None,
            )?;
            if v != Value::Null {
                values.push(v)
            }
        }
        match reducer {
            "min_non_null" => Ok(values.into_iter().min().unwrap_or(Value::Null)),
            "max_non_null" => Ok(values.into_iter().max().unwrap_or(Value::Null)),
            "list_sorted" => {
                values.sort();
                Ok(Value::List(values))
            }
            "sum" => {
                let mut it = values.into_iter();
                let start = it.next().unwrap_or(Value::Int(0));
                it.try_fold(start, |a, b| meanwhile_vm::add(&a, &b))
            }
            _ => Err(bad()),
        }
    }
    pub(super) fn step(&mut self, cx: &Execution<'_>, b: Bindings, mut step: Step) -> ResultOf<()> {
        let graph = view(
            cx.snapshot,
            cx.packs,
            &self.req.token,
            &self.working,
            &self.req.batch.overlays,
        )?;
        let Some(Value::Map(mut fields)) = graph.component(step.clock.clone(), step.component)?
        else {
            return Err(missing());
        };
        let start = integer(fields.remove(&step.field).ok_or_else(missing)?)?;
        if start == step.target {
            return Ok(());
        }
        if start > step.target {
            return Err(bad());
        }
        step.remaining = step.remaining.checked_sub(1).ok_or_else(exhausted)?;
        self.budget.charge(BudgetKind::Steps, 1)?;
        let clock = Value::Ref(step.clock.clone());
        let spec = cx.packs.indexes.get(&step.index).ok_or_else(bad)?;
        let mut index = StepIndex {
            base: &graph,
            changed: BTreeMap::new(),
        };
        for (entity, components) in &self.working.components {
            let Some(Value::Map(fields)) = components.get(&spec.target_component) else {
                continue;
            };
            if graph.scope(entity).as_ref() != Some(&b.scope) || !graph.visible(entity)? {
                continue;
            }
            let key =
                changes::ordered_key(cx.packs, &graph, &mut self.budget, spec, entity, fields)?;
            // The working set retains hidden references for publication. As on
            // snapshot reads, suppress the entire key before scheduling a step.
            let key = match key {
                Some(values) if graph.readable_key(&values)? => Some(values),
                _ => None,
            };
            index.changed.insert(entity.clone(), key);
        }
        let due = IndexEngine::index_min(
            &index,
            std::slice::from_ref(&b.scope),
            &step.index,
            std::slice::from_ref(&clock),
            Bound::Excluded(Value::Int(start)),
            Bound::Included(Value::Int(step.target)),
            &mut self.budget,
        )?;
        let mut next = due
            .map(|hit| integer(hit.sort_key.get(1).cloned().ok_or_else(bad)?))
            .transpose()?;
        if let Some(name) = &step.hook {
            let point = self.reduce(
                cx,
                name,
                vec![clock, Value::Int(start), Value::Int(step.target)],
                "min_non_null",
            )?;
            if point != Value::Null {
                let at = integer(point)?;
                if at <= start || at > step.target {
                    return Err(bad());
                }
                next = Some(next.unwrap_or(at).min(at));
            }
        }
        let end = next.unwrap_or(step.target);
        self.patch(
            cx,
            &b,
            &step.clock,
            step.component,
            Fields::from([(step.field.clone(), Value::Int(end))]),
        )?;
        let mut inner = b.clone();
        inner.node = Some(step.clock.clone());
        inner.params.extend([
            Value::Int(start),
            Value::Int(end),
            Value::Bool(next.is_some()),
        ]);
        if end < step.target {
            self.stack.push(Work::Step(
                b,
                Step {
                    body: step.body.clone(),
                    ..step
                },
            ));
        }
        self.push(&inner, &step.body);
        Ok(())
    }
}
