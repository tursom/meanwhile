//! Compile one stage of blueprint evolution. Pack compilation validates the
//! target in isolation. Only the second pass, against a concrete source, may
//! return an executable migration. Both use the regular checked scalar VM.

use super::{
    expr::{Env, Scope},
    schema::Ty,
    *,
};

#[derive(Debug)]
pub struct MigrationPlan {
    pub steps: Vec<Transform>,
    pub assertions: Vec<Assertion>,
}

#[derive(Debug)]
pub struct Transform {
    pub component: CompTypeId,
    pub fields: BTreeMap<String, ExprPlan>,
}

#[derive(Debug)]
pub struct Assertion {
    pub component: CompTypeId,
    pub expr: ExprPlan,
}

#[derive(Debug)]
pub struct InstallationPlan {
    pub steps: Vec<Attach>,
}

#[derive(Debug)]
pub struct Attach {
    pub target: TargetKind,
    pub select: ExprPlan,
    pub component: CompTypeId,
    pub fields: BTreeMap<String, ExprPlan>,
}

/// `Param` is indexed by sorted parameter name. `EventField` is indexed by
/// sorted source field name in a transform and target field name in an
/// assertion. The caller selects the source document by version and digest.
pub fn compile_migration(
    doc: &BlueprintDoc,
    migration: &Migration,
    before: &CompiledPackSet,
    after: &CompiledPackSet,
) -> Result<MigrationPlan, KernelError> {
    let index = doc
        .migrations
        .iter()
        .position(|item| item == migration)
        .ok_or_else(|| at(invalid("undeclared migration"), doc, "migrations"))?;
    let path = format!("migrations.{index}");
    if !has_version(before, doc, migration.from) || !has_version(after, doc, doc.pack.version) {
        return Err(at(invalid("migration version mismatch"), doc, &path));
    }
    let mut meter = BudgetMeter::new(BudgetLimit::default());
    let mut cx = Compiler {
        doc,
        after,
        meter: &mut meter,
    };
    let resolved = after.resolve_types(doc)?;
    cx.migration(&resolved.migrations[index], Some(before), &path)
        .map_err(|e| at(e, doc, &path))
}

/// Selectors see only `has(self, component)` on the candidate entity. The VM
/// resolves `SelfEntity` through `current_node` for both node and edge rows.
pub fn compile_installation(
    doc: &BlueprintDoc,
    installation: &Installation,
    after: &CompiledPackSet,
) -> Result<InstallationPlan, KernelError> {
    if doc.installation.as_ref() != Some(installation) {
        return Err(at(invalid("undeclared installation"), doc, "installation"));
    }
    if !has_version(after, doc, doc.pack.version) {
        return Err(at(
            invalid("installation version mismatch"),
            doc,
            "installation",
        ));
    }
    let mut meter = BudgetMeter::new(BudgetLimit::default());
    let mut cx = Compiler {
        doc,
        after,
        meter: &mut meter,
    };
    let resolved = after.resolve_types(doc)?;
    cx.installation(resolved.installation.as_ref().unwrap())
        .map_err(|e| at(e, doc, "installation"))
}

fn has_version(plan: &CompiledPackSet, doc: &BlueprintDoc, version: u32) -> bool {
    plan.pack_order
        .iter()
        .any(|(id, v)| *id == doc.pack.id && *v == version)
}

pub(super) fn validate(packs: &Packages, after: &CompiledPackSet) -> Check<()> {
    let mut meter = BudgetMeter::new(BudgetLimit::default());
    for &doc in &packs.order {
        let mut ids = BTreeSet::new();
        let mut cx = Compiler {
            doc,
            after,
            meter: &mut meter,
        };
        for (i, migration) in doc.migrations.iter().enumerate() {
            let path = format!("migrations.{i}");
            if !ids.insert(&migration.id) {
                return Err(at(invalid("duplicate migration id"), doc, &path));
            }
            cx.migration(migration, None, &path)
                .map_err(|e| at(e, doc, &path))?;
        }
        if let Some(installation) = &doc.installation {
            cx.installation(installation)
                .map_err(|e| at(e, doc, "installation"))?;
        }
    }
    Ok(())
}

fn component<'a>(
    doc: &BlueprintDoc,
    plan: &'a CompiledPackSet,
    name: &str,
    allow_dependency: bool,
) -> Check<(CompTypeId, &'a CompiledCompSchema)> {
    let (owner, local) = name.rsplit_once('.').unwrap_or((&doc.pack.id, name));
    let allowed = if owner == doc.pack.id {
        doc.components.contains_key(local)
    } else {
        allow_dependency && doc.requires.iter().any(|dep| dep.id == owner)
    };
    if !allowed {
        return Err(invalid(format!(
            "component outside evolution scope: {name}"
        )));
    }
    let full = format!("{owner}.{local}");
    let (&id, schema) = plan
        .comp_by_name
        .get(&full)
        .and_then(|id| plan.comp_schemas.get(id).map(|s| (id, s)))
        .ok_or_else(|| invalid(format!("missing component {full}")))?;
    if schema.ephemeral {
        return Err(invalid(format!("ephemeral component in evolution: {full}")));
    }
    Ok((id, schema))
}

pub(super) fn selector_component(
    doc: &BlueprintDoc,
    after: &CompiledPackSet,
    name: &str,
    target: TargetKind,
) -> Check<CompTypeId> {
    let (id, schema) = component(doc, after, name, true)?;
    if target != TargetKind::Any {
        Ty::Ref(schema.target).expect(&Ty::Ref(target))?;
    }
    Ok(id)
}

fn parameters(
    doc: &BlueprintDoc,
    path: &str,
    params: &BTreeMap<String, FieldSchema>,
    enums: &EnumTable,
    meter: &mut BudgetMeter,
) -> Check<Env> {
    for (name, field) in params {
        let locate = |e| at(e, doc, &format!("{path}.params.{name}"));
        schema::validate_field(field, enums).map_err(locate)?;
        if !ident(name)
            || matches!(
                Ty::parse(&field.ty)?.required(),
                Ty::Ref(_) | Ty::List(_) | Ty::Map(_) | Ty::Record(_)
            )
        {
            return Err(locate(invalid("expected a named scalar parameter")));
        }
    }
    Env::evolution(params, "params", meter)
}

struct Compiler<'a> {
    doc: &'a BlueprintDoc,
    after: &'a CompiledPackSet,
    meter: &'a mut BudgetMeter,
}

impl Compiler<'_> {
    fn expression(
        &mut self,
        scope: Scope<'_>,
        params: &Env,
        path: &str,
        source: &str,
        ty: Ty,
    ) -> Check<ExprPlan> {
        let locate = |e| at(e, self.doc, path);
        let (plan, actual) = expr::compile(
            scope, self.after, self.doc, params, source, None, self.meter,
        )
        .map_err(locate)?;
        ty.expect_in(&actual, &self.after.enums).map_err(locate)?;
        self.meter
            .charge(BudgetKind::VmOps, plan.ops.len() as u64)
            .map_err(locate)?;
        // Fixed billing unit, independent of the Rust enum's platform layout.
        self.meter
            .charge(BudgetKind::Bytes, 96 * plan.ops.len() as u64)
            .map_err(locate)?;
        Ok(plan)
    }

    fn fields(
        &mut self,
        scope: Scope<'_>,
        params: &Env,
        path: &str,
        values: &BTreeMap<String, ExprAst>,
        target: &CompiledCompSchema,
    ) -> Check<BTreeMap<String, ExprPlan>> {
        for (key, field) in &target.fields {
            if !values.contains_key(key)
                && !(matches!(scope, Scope::Installation) && field.default.is_some())
            {
                return Err(at(
                    invalid(format!("missing target field {key}")),
                    self.doc,
                    path,
                ));
            }
        }
        values
            .iter()
            .map(|(key, source)| {
                let p = format!("{path}.fields.{key}");
                let ty = schema::field_type(target, key).map_err(|e| at(e, self.doc, &p))?;
                let plan = self.expression(scope, params, &p, source, ty)?;
                Ok((key.clone(), plan))
            })
            .collect()
    }

    fn migration(
        &mut self,
        migration: &Migration,
        before: Option<&CompiledPackSet>,
        path: &str,
    ) -> Check<MigrationPlan> {
        let doc = self.doc;
        if !ident(&migration.id)
            || migration.to != doc.pack.version
            || migration.from > migration.to
            || (migration.from == migration.to && migration.from_doc_id.is_none())
        {
            return Err(invalid("invalid migration id or version path"));
        }
        if let Some(digest) = &migration.from_doc_id {
            if !digest.strip_prefix("sha256:").is_some_and(|s| {
                s.len() == 64 && s.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
            }) {
                return Err(invalid("invalid migration source digest"));
            }
        }
        if migration.steps.is_empty() && migration.assertions.is_empty() {
            return Err(invalid("empty migration"));
        }
        let params = parameters(doc, path, &migration.params, &self.after.enums, self.meter)?;
        let mut written = BTreeSet::new();
        let mut steps = Vec::new();
        for (
            i,
            MigrationStep::TransformComponent {
                component: name,
                fields,
            },
        ) in migration.steps.iter().enumerate()
        {
            let path = format!("{path}.steps.{i}");
            let locate = |e| at(e, doc, &path);
            self.meter.charge(BudgetKind::Steps, 1).map_err(locate)?;
            let (id, target) = component(doc, self.after, name, false).map_err(locate)?;
            if !written.insert(id) {
                return Err(locate(invalid("duplicate component transform")));
            }
            let old = if let Some(before) = before {
                let (source_id, source) = component(doc, before, name, false).map_err(locate)?;
                if source_id != id
                    || source.target != target.target
                    || source.role != target.role
                    || source.edge_index != target.edge_index
                {
                    return Err(locate(invalid("incompatible component identity")));
                }
                Some(Env::evolution(&source.fields, "old", self.meter).map_err(locate)?)
            } else {
                None
            };
            let scope = match (&old, before) {
                (Some(row), Some(source)) => Scope::Row(row, &source.enums),
                _ => Scope::UnboundTransform,
            };
            let fields = self.fields(scope, &params, &path, fields, target)?;
            if let Some(before) = before {
                let consumed: BTreeSet<_> = fields
                    .values()
                    .flat_map(|p| &p.ops)
                    .filter_map(|op| match op {
                        ExprOp::LoadSlot(_, SlotRef::EventField(i)) => Some(*i),
                        _ => None,
                    })
                    .collect();
                if consumed.len() != before.comp_schemas[&id].fields.len() {
                    return Err(locate(invalid("migration would discard source fields")));
                }
                steps.push(Transform {
                    component: id,
                    fields,
                });
            }
        }
        let mut rows = BTreeMap::new();
        let mut assertions = Vec::new();
        for (i, assertion) in migration.assertions.iter().enumerate() {
            let path = format!("{path}.assertions.{i}");
            let locate = |e| at(e, doc, &path);
            self.meter.charge(BudgetKind::Steps, 1).map_err(locate)?;
            let (id, target) =
                component(doc, self.after, &assertion.component, false).map_err(locate)?;
            if let std::collections::btree_map::Entry::Vacant(entry) = rows.entry(id) {
                entry.insert(Env::evolution(&target.fields, "new", self.meter).map_err(locate)?);
            }
            let expr = self.expression(
                Scope::Row(&rows[&id], &self.after.enums),
                &params,
                &format!("{path}.expr"),
                &assertion.expr,
                Ty::Bool,
            )?;
            assertions.push(Assertion {
                component: id,
                expr,
            });
        }
        Ok(MigrationPlan { steps, assertions })
    }

    fn installation(&mut self, installation: &Installation) -> Check<InstallationPlan> {
        let doc = self.doc;
        let params = parameters(
            doc,
            "installation",
            &installation.params,
            &self.after.enums,
            self.meter,
        )?;
        if installation.steps.is_empty() {
            return Err(invalid("empty installation"));
        }
        let mut steps = Vec::new();
        let mut written = BTreeSet::new();
        for (
            i,
            InstallationStep::AttachComponent {
                component: name,
                target,
                select,
                fields,
            },
        ) in installation.steps.iter().enumerate()
        {
            let path = format!("installation.steps.{i}");
            let locate = |e| at(e, doc, &path);
            self.meter.charge(BudgetKind::Steps, 1).map_err(locate)?;
            let (id, schema) = component(doc, self.after, name, false).map_err(locate)?;
            if !written.insert(id) {
                return Err(locate(invalid("duplicate component attachment")));
            }
            Ty::Ref(schema.target)
                .expect(&Ty::Ref(*target))
                .map_err(locate)?;
            let select = self.expression(
                Scope::Selector(*target),
                &params,
                &format!("{path}.select"),
                select,
                Ty::Bool,
            )?;
            let fields = self.fields(Scope::Installation, &params, &path, fields, schema)?;
            steps.push(Attach {
                target: *target,
                select,
                component: id,
                fields,
            });
        }
        Ok(InstallationPlan { steps })
    }
}
