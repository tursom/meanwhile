//! Resolve exactly one hop and check compatibility before touching instances.
use super::*;
use crate::eval::reject_collections;
use meanwhile_blueprint::EnumTable;
use meanwhile_compiler::evolution::{
    compile_installation, compile_migration, InstallationPlan, MigrationPlan,
};

#[derive(Default)]
pub(super) struct Plan {
    pub migrations: Vec<(MigrationPlan, Vec<Value>)>,
    pub installations: Vec<Install>,
    pub additions: BTreeMap<CompTypeId, Fields>,
    pub counts: BTreeMap<CompTypeId, AttachmentCounts>,
    pub scan: bool,
}

pub(super) struct Install {
    pub plan: InstallationPlan,
    pub params: Vec<Value>,
    pub selected: Option<BTreeMap<EntityRef, u64>>,
}

fn parameters(
    schema: &BTreeMap<String, FieldSchema>,
    enums: &EnumTable,
    input: Option<&BTreeMap<String, Scalar>>,
    budget: &mut BudgetMeter,
) -> ResultOf<Vec<Value>> {
    if input.is_some_and(|m| m.keys().any(|k| !schema.contains_key(k))) {
        return Err(invalid("unknown blueprint parameter"));
    }
    schema
        .iter()
        .map(|(key, spec)| {
            let bad = || invalid(format!("missing or invalid blueprint parameter {key}"));
            let ty = spec
                .ty
                .strip_prefix("optional(")
                .and_then(|s| s.strip_suffix(')'))
                .unwrap_or(&spec.ty);
            let value = match input.and_then(|m| m.get(key)) {
                None => spec.default_literal()?.ok_or_else(bad)?,
                Some(Scalar::Int(n)) if ty == "float" => {
                    Value::Float(FiniteF64::new(*n as f64).ok_or_else(bad)?)
                }
                Some(Scalar::Str(s)) if ty == "float" => {
                    Value::Float(s.parse().ok().and_then(FiniteF64::new).ok_or_else(bad)?)
                }
                Some(Scalar::Int(n)) if ty == "decimal" => {
                    Value::Decimal(n.to_string().parse().map_err(|_| bad())?)
                }
                Some(Scalar::Int(n)) if ty == "rational" => {
                    Value::Rational(n.to_string().parse().map_err(|_| bad())?)
                }
                Some(Scalar::Str(s)) if ty == "decimal" => {
                    Value::Decimal(s.parse().map_err(|_| bad())?)
                }
                Some(Scalar::Str(s)) if ty == "rational" => {
                    Value::Rational(s.parse().map_err(|_| bad())?)
                }
                Some(Scalar::Null) => Value::Null,
                Some(Scalar::Bool(b)) => Value::Bool(*b),
                Some(Scalar::Int(n)) => Value::Int(*n),
                Some(Scalar::Float(n)) => Value::Float(*n),
                Some(Scalar::Str(s)) => Value::Str(s.clone()),
            };
            charge_value(budget, &value)?;
            crate::validate_value_in(&value, &spec.ty, enums, &|_| Ok(false)).map_err(|_| bad())?;
            if !spec.in_bounds(&value) {
                return Err(bad());
            }
            Ok(value)
        })
        .collect()
}

#[test]
fn finite_float_parameters_are_typed_and_bounded() {
    use serde::de::value::{Error, F64Deserializer, U64Deserializer};
    let decode = |n| Scalar::deserialize(F64Deserializer::<Error>::new(n));
    assert!(decode(f64::INFINITY).is_err());
    assert!(Scalar::deserialize(U64Deserializer::<Error>::new(u64::MAX)).is_err());
    let schema = BTreeMap::from([(
        "gain".into(),
        FieldSchema {
            ty: "optional(float)".into(),
            min: Some(0),
            max: Some(2),
            default: None,
        },
    )]);
    let params = |gain| {
        parameters(
            &schema,
            &EnumTable::new(),
            Some(&BTreeMap::from([("gain".into(), gain)])),
            &mut BudgetMeter::new(Default::default()),
        )
    };
    for input in [decode(1.25).unwrap(), Scalar::Str("1.25".into())] {
        assert_eq!(
            params(input).unwrap(),
            [Value::Float(FiniteF64::new(1.25).unwrap())]
        );
    }
    assert!(params(decode(2.25).unwrap()).is_err());
    assert!(params(Scalar::Str("NaN".into())).is_err());
}

// The resolved type name can stay unchanged while its allowed values shrink.
fn enum_narrowed(mut ty: &str, before: &EnumTable, after: &EnumTable) -> bool {
    while let Some(inner) = ty
        .strip_prefix("optional(")
        .or_else(|| ty.strip_prefix("list("))
        .or_else(|| ty.strip_prefix("map(str,"))
        .and_then(|s| s.strip_suffix(')'))
    {
        ty = inner;
    }
    before.get(ty).is_some_and(|old| {
        after
            .get(ty)
            .is_none_or(|new| !old.values.is_subset(&new.values))
    })
}

fn selection(
    choice: &InstallationChoice,
    token: &AuthorityToken,
    budget: &mut BudgetMeter,
) -> ResultOf<Option<BTreeMap<EntityRef, u64>>> {
    if choice.mode != InstallationMode::Selected {
        if !choice.entities.is_empty() {
            return Err(invalid("entities require selected installation"));
        }
        return Ok(None);
    }
    if choice.entities.is_empty() {
        return Err(invalid("empty installation selection"));
    }
    let mut selected = BTreeMap::new();
    for item in &choice.entities {
        if !token.scope_grants.contains_key(&item.scope) {
            return Err(denied());
        }
        budget.charge(
            BudgetKind::Bytes,
            (item.scope.0.len() + item.id.len() + 64) as u64,
        )?;
        let id = match item.kind {
            EntityKind::Node => EntityId::Node(NodeId(item.id.clone())),
            EntityKind::Edge => EntityId::Edge(EdgeId(item.id.clone())),
        };
        let entity = EntityRef::Persistent {
            scope: item.scope.clone(),
            id,
        };
        if item.id.is_empty() || selected.insert(entity, item.generation).is_some() {
            return Err(invalid("invalid or duplicate installation selection"));
        }
    }
    Ok(Some(selected))
}

impl Plan {
    pub fn writes(&self) -> BTreeSet<CompTypeId> {
        self.additions
            .keys()
            .copied()
            .chain(
                self.migrations
                    .iter()
                    .flat_map(|(m, _)| m.steps.iter().map(|s| s.component)),
            )
            .chain(
                self.installations
                    .iter()
                    .flat_map(|i| i.plan.steps.iter().map(|s| s.component)),
            )
            .collect()
    }

    pub fn compile(
        before: &CompiledPackSet,
        after: &CompiledPackSet,
        docs: &[BlueprintDoc],
        options: &Options,
        token: &AuthorityToken,
        budget: &mut BudgetMeter,
    ) -> ResultOf<Self> {
        let mut plan = Self::default();
        // Check before traversing any instances, including when the target
        // is empty. Evolution's VM frame also has no graph traversal methods.
        for id in after.indexes.values().filter_map(|spec| spec.filter_expr) {
            reject_collections(
                after
                    .expr_plans
                    .get(id as usize)
                    .ok_or_else(|| invalid("unknown index filter"))?,
            )?;
        }
        let mut sources: BTreeMap<_, _> =
            before.pack_order.iter().map(|(id, v)| (id, *v)).collect();
        let mut targets: BTreeMap<_, _> = docs.iter().map(|d| (&d.pack.id, d)).collect();
        let mut installs: BTreeMap<_, _> =
            options.installation.iter().map(|c| (&c.id, c)).collect();
        let mut params: BTreeMap<_, _> = options.migration_params.iter().collect();
        if installs.len() != options.installation.len() || targets.len() != docs.len() {
            return Err(invalid("duplicate blueprint or installation choice"));
        }
        // Compiler order fixes the order of dependent installations, even if
        // documents and choices arrived in another order.
        for (id, to) in &after.pack_order {
            let doc = targets
                .remove(id)
                .filter(|d| d.pack.version == *to)
                .ok_or_else(|| invalid("target blueprint mismatch"))?;
            // Evolution compiles a second time from the original lock documents.
            let resolved;
            let doc = if !doc.migrations.is_empty() || doc.installation.is_some() {
                resolved = after.resolve_types(doc)?;
                &resolved
            } else {
                doc
            };
            if let Some(from) = sources.remove(id) {
                if from > *to {
                    return Err(invalid("blueprint downgrade is unsupported"));
                }
                let mut candidates = doc.migrations.iter().filter(|m| {
                    m.from == from
                        && m.to == *to
                        && match &m.from_doc_id {
                            Some(digest) => options.source_doc_ids.get(id) == Some(digest),
                            None => from < *to,
                        }
                });
                if let Some(migration) = candidates.next() {
                    if candidates.next().is_some() {
                        return Err(invalid(format!("ambiguous migration for {id}")));
                    }
                    let args = params.remove(id);
                    if args.is_some_and(|m| m.keys().any(|k| *k != migration.id)) {
                        return Err(invalid(format!("unexpected migration parameters for {id}")));
                    }
                    let values = parameters(
                        &migration.params,
                        &after.enums,
                        args.and_then(|m| m.get(&migration.id)),
                        budget,
                    )?;
                    let compiled = compile_migration(doc, migration, before, after)?;
                    for step in &compiled.steps {
                        step.fields.values().try_for_each(reject_collections)?;
                    }
                    for assertion in &compiled.assertions {
                        reject_collections(&assertion.expr)?;
                    }
                    plan.migrations.push((compiled, values));
                }
            }
            if let Some(choice) = installs.remove(id) {
                let selected = selection(choice, token, budget)?;
                if choice.mode == InstallationMode::RulesOnly {
                    if !choice.params.is_empty() {
                        return Err(invalid("rules_only takes no parameters"));
                    }
                    continue;
                }
                let installation = doc
                    .installation
                    .as_ref()
                    .ok_or_else(|| invalid(format!("no installation declared for {id}")))?;
                let compiled = compile_installation(doc, installation, after)?;
                for step in &compiled.steps {
                    reject_collections(&step.select)?;
                    step.fields.values().try_for_each(reject_collections)?;
                    plan.counts.entry(step.component).or_default();
                }
                plan.installations.push(Install {
                    plan: compiled,
                    params: parameters(
                        &installation.params,
                        &after.enums,
                        Some(&choice.params),
                        budget,
                    )?,
                    selected,
                });
            }
        }
        if !sources.is_empty() || !targets.is_empty() || !installs.is_empty() || !params.is_empty()
        {
            return Err(invalid(
                "missing blueprint or unused migration or installation choice",
            ));
        }
        // 同一调用表达式的依赖函数也可能已经改变。目标锁带规则时不靠文本比较
        // 推断兼容，按现有演进预算扫描历史数据并以目标计划重新验证。
        plan.scan = !plan.migrations.is_empty()
            || !plan.installations.is_empty()
            || !after.component_checks.is_empty()
            || !after.value_checks.is_empty();
        plan.compatibility(before, after, budget)?;
        Ok(plan)
    }

    fn compatibility(
        &mut self,
        before: &CompiledPackSet,
        after: &CompiledPackSet,
        budget: &mut BudgetMeter,
    ) -> ResultOf<()> {
        // 同名值类型的布局变化不会改变外层字段的类型字符串，不能误判为兼容升级。
        for (name, branches) in &before.value_unions {
            if after.value_unions.get(name) != Some(branches) {
                return Err(invalid(format!("changing union {name} is unsupported")));
            }
        }
        for (name, old) in &before.value_types {
            if after
                .value_types
                .get(name)
                .is_none_or(|spec| spec.fields != old.fields)
            {
                return Err(invalid(format!(
                    "changing value component {name} is unsupported"
                )));
            }
            self.scan |= old
                .fields
                .values()
                .any(|f| enum_narrowed(&f.ty, &before.enums, &after.enums));
        }
        let transformed: BTreeSet<_> = self
            .migrations
            .iter()
            .flat_map(|(m, _)| m.steps.iter().map(|step| step.component))
            .collect();
        for (name, id) in &before.comp_by_name {
            if after.comp_by_name.get(name) != Some(id) {
                return Err(invalid(format!("removed or renumbered component {name}")));
            }
            let old = &before.comp_schemas[id];
            let new = &after.comp_schemas[id];
            if old.target != new.target
                || old.ephemeral != new.ephemeral
                || old.role != new.role
                || old.edge_index != new.edge_index
            {
                return Err(invalid(format!(
                    "incompatible component metadata for {name}"
                )));
            }
            if transformed.contains(id) {
                continue;
            }
            self.scan |= new.requires.iter().any(|r| !old.requires.contains(r));
            for (key, source) in &old.fields {
                let target = new
                    .fields
                    .get(key)
                    .filter(|field| field.ty == source.ty)
                    .ok_or_else(|| invalid(format!("{name}.{key} needs an explicit migration")))?;
                self.scan |= target
                    .min
                    .is_some_and(|min| source.min.is_none_or(|v| min > v))
                    || target
                        .max
                        .is_some_and(|max| source.max.is_none_or(|v| max < v))
                    || (!old.ephemeral && enum_narrowed(&source.ty, &before.enums, &after.enums));
            }
            if new.fields.len() != old.fields.len() {
                // Absence of a default is legal only if the scan proves there
                // are no instances. Existing fields always keep their value.
                self.scan = true;
                let defaults = self.additions.entry(*id).or_default();
                for (key, target) in &new.fields {
                    if !old.fields.contains_key(key) {
                        if let Some(value) = target.default_literal()? {
                            charge_value(budget, &value)?;
                            defaults.insert(key.clone(), value);
                        }
                    }
                }
            }
        }
        Ok(())
    }
}
