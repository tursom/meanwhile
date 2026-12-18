use super::*;
use meanwhile_blueprint::ExprPlan;
use meanwhile_vm::{EvalContext, ScalarVm};

/// A migration can only read the supplied slots. Selectors can additionally
/// test membership on self. Index filters get exactly one target component.
#[derive(Default)]
pub(super) struct Frame<'a> {
    entity: Option<&'a EntityRef>,
    index: Option<(CompTypeId, &'a Fields)>,
    params: &'a [Value],
    slots: Vec<&'a Value>,
    membership: Option<&'a Components>,
}

impl EvalContext for Frame<'_> {
    fn param(&self, idx: u16) -> Option<&Value> {
        self.params.get(usize::from(idx))
    }
    fn event_field(&self, idx: u16) -> Option<&Value> {
        self.slots.get(usize::from(idx)).copied()
    }
    fn current_node(&self) -> Option<EntityRef> {
        self.entity.cloned()
    }
    fn current_edge(&self) -> Option<EntityRef> {
        self.entity
            .filter(|e| {
                matches!(
                    e,
                    EntityRef::Persistent {
                        id: EntityId::Edge(_),
                        ..
                    }
                )
            })
            .cloned()
    }
    fn accumulator(&self) -> Option<&Value> {
        None
    }
    fn has_comp(&self, target: EntityRef, comp: CompTypeId) -> ResultOf<bool> {
        if self.entity != Some(&target) {
            return Err(denied());
        }
        if let Some(components) = self.membership {
            return Ok(components.contains_key(&comp));
        }
        if self.index.is_some_and(|(c, _)| c == comp) {
            return Ok(true);
        }
        Err(denied())
    }
    fn get_field(&self, target: EntityRef, comp: CompTypeId, field: &str) -> ResultOf<Value> {
        let (_, fields) = self
            .index
            .filter(|(c, _)| *c == comp && self.entity == Some(&target))
            .ok_or_else(denied)?;
        fields
            .get(field)
            .cloned()
            .ok_or_else(|| invalid("missing index field"))
    }
}

impl<'a> Frame<'a> {
    pub fn index(entity: &'a EntityRef, comp: CompTypeId, fields: &'a Fields) -> Self {
        Self {
            entity: Some(entity),
            index: Some((comp, fields)),
            ..Self::default()
        }
    }

    fn bound(schema: &CompiledCompSchema, value: &'a Value, params: &'a [Value]) -> ResultOf<Self> {
        let Value::Map(fields) = value else {
            return Err(invalid("expected component fields"));
        };
        if fields.keys().ne(schema.fields.keys()) {
            return Err(invalid("incomplete migration input"));
        }
        // Both maps are sorted by the very same schema keys. Never let a
        // missing field shift the remaining VM event slots.
        Ok(Self {
            params,
            slots: fields.values().collect(),
            ..Self::default()
        })
    }

    fn compute(
        &self,
        expressions: &BTreeMap<String, ExprPlan>,
        budget: &mut BudgetMeter,
    ) -> ResultOf<Fields> {
        expressions
            .iter()
            .map(|(key, expr)| {
                let value = ScalarVm::eval(expr, self, budget)?;
                charge_value(budget, &value)?;
                Ok((key.clone(), value))
            })
            .collect()
    }
}

impl plan::Plan {
    pub fn migrate(
        &self,
        before: &CompiledPackSet,
        after: &CompiledPackSet,
        old: &Components,
        new: &mut Components,
        budget: &mut BudgetMeter,
    ) -> ResultOf<()> {
        budget.charge(BudgetKind::Scans, self.additions.len() as u64)?;
        for (comp, defaults) in &self.additions {
            if let Some(Value::Map(fields)) = new.get_mut(comp) {
                budget.charge(BudgetKind::Steps, 1)?;
                fields.extend(defaults.clone());
            }
        }
        for (migration, params) in &self.migrations {
            budget.charge(
                BudgetKind::Scans,
                (migration.steps.len() + migration.assertions.len()) as u64,
            )?;
            for step in &migration.steps {
                let Some(value) = old.get(&step.component) else {
                    continue;
                };
                budget.charge(BudgetKind::Steps, 1)?;
                let frame = Frame::bound(&before.comp_schemas[&step.component], value, params)?;
                new.insert(
                    step.component,
                    Value::Map(frame.compute(&step.fields, budget)?),
                );
            }
        }
        for (migration, params) in &self.migrations {
            for assertion in &migration.assertions {
                let Some(value) = new.get(&assertion.component) else {
                    continue;
                };
                budget.charge(BudgetKind::Steps, 1)?;
                let frame = Frame::bound(&after.comp_schemas[&assertion.component], value, params)?;
                if ScalarVm::eval(&assertion.expr, &frame, budget)? != Value::Bool(true) {
                    return Err(KernelError::new(
                        ErrorCode::GuardRejected,
                        "migration assertion failed",
                    ));
                }
            }
        }
        Ok(())
    }

    pub fn install(
        &mut self,
        after: &CompiledPackSet,
        entity: &EntityRef,
        generation: u64,
        new: &mut Components,
        budget: &mut BudgetMeter,
    ) -> ResultOf<()> {
        let EntityRef::Persistent { id, .. } = entity else {
            return Err(denied());
        };
        budget.charge(BudgetKind::Scans, self.installations.len() as u64)?;
        for install in &mut self.installations {
            if let Some(selected) = &mut install.selected {
                let Some(expected) = selected.remove(entity) else {
                    continue;
                };
                if expected != generation {
                    return Err(KernelError::new(
                        ErrorCode::VersionConflict,
                        "selected entity generation changed",
                    ));
                }
            }
            let mut matched = false;
            budget.charge(BudgetKind::Scans, install.plan.steps.len() as u64)?;
            for step in &install.plan.steps {
                if !fits(step.target, id) {
                    continue;
                }
                budget.charge(BudgetKind::Steps, 1)?;
                let selector = Frame {
                    entity: Some(entity),
                    membership: Some(new),
                    params: &install.params,
                    ..Frame::default()
                };
                let counts = self
                    .counts
                    .get_mut(&step.component)
                    .expect("compiled installation step");
                if ScalarVm::eval(&step.select, &selector, budget)? != Value::Bool(true) {
                    counts.not_matched += 1;
                    continue;
                }
                matched = true;
                counts.matched += 1;
                if new.contains_key(&step.component) {
                    counts.already_present += 1;
                    continue;
                }
                let frame = Frame {
                    params: &install.params,
                    ..Frame::default()
                };
                let mut fields = frame.compute(&step.fields, budget)?;
                for (key, spec) in &after.comp_schemas[&step.component].fields {
                    if !fields.contains_key(key) {
                        let value = spec
                            .default_literal()?
                            .ok_or_else(|| invalid(format!("missing installation field {key}")))?;
                        charge_value(budget, &value)?;
                        fields.insert(key.clone(), value);
                    }
                }
                new.insert(step.component, Value::Map(fields));
                counts.attached += 1;
            }
            if install.selected.is_some() && !matched {
                return Err(KernelError::new(
                    ErrorCode::GuardRejected,
                    "selected entity does not match installation",
                ));
            }
        }
        Ok(())
    }
}
