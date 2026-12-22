mod actions;
mod checks;
mod graph;
mod guides;
mod queries;

use super::{
    expr::Env,
    schema::{field_type, Ty},
    *,
};

pub(super) fn lower(packs: &Packages, plan: &mut CompiledPackSet) -> Check<()> {
    lower_with_diagnostics(packs, plan, None)
}

pub(super) fn lower_with_diagnostics(
    packs: &Packages,
    plan: &mut CompiledPackSet,
    mut diagnostics: Option<&mut Vec<KernelError>>,
) -> Check<()> {
    let mut meter = BudgetMeter::new(BudgetLimit::default());
    let mut ordinal = 0x8000_0000;
    let mut routes = BTreeMap::new();
    let (mut compiled, focus) = guide::collect(packs, &plan.enums)?;
    for &doc in &packs.order {
        let mut cx = Lower {
            packs,
            doc,
            plan,
            focus: &focus,
            meter: &mut meter,
            ordinal: &mut ordinal,
            on: None,
            routes: &mut routes,
            diagnostics: diagnostics.as_deref_mut(),
        };
        cx.declarations()?;
        cx.checks()?;
        cx.pack_guide(&mut compiled)?;
        cx.actions()?;
        cx.queries()?;
    }
    actions::check_cycles(&routes)?;
    guide::finish(packs, plan, compiled)?;
    for hooks in plan.extension_hooks.values_mut() {
        hooks.sort_by(|a, b| (&a.pack_id, &a.hook_name).cmp(&(&b.pack_id, &b.hook_name)));
    }
    Ok(())
}

struct Lower<'a, 'p> {
    packs: &'a Packages<'a>,
    doc: &'a BlueprintDoc,
    plan: &'p mut CompiledPackSet,
    focus: &'p Env,
    meter: &'p mut BudgetMeter,
    ordinal: &'p mut u32,
    on: Option<String>,
    routes: &'p mut BTreeMap<(String, String), SourceSpan>,
    diagnostics: Option<&'p mut Vec<KernelError>>,
}

impl<'a> Lower<'a, '_> {
    fn mark(&mut self, path: &str) {
        self.plan
            .source_map
            .insert(*self.ordinal, self.doc.span(path));
        *self.ordinal += 1;
    }

    fn component(&self, name: &str) -> Check<CompTypeId> {
        Ok(self.plan.comp_by_name[&self.packs.component(self.doc, name)?])
    }

    fn infer(&mut self, env: &Env, path: &str, source: &str) -> Check<(ExprPlanId, Ty)> {
        let (id, ty) = self.expression(env, path, source, None)?;
        if matches!(ty.required(), Ty::EnumSymbols(_)) {
            return Err(at(
                error(
                    ErrorCode::CompileError,
                    "cannot infer enum type; use Enum.member",
                ),
                self.doc,
                path,
            ));
        }
        Ok((id, ty))
    }

    fn expression(
        &mut self,
        env: &Env,
        path: &str,
        source: &str,
        expected: Option<&Ty>,
    ) -> Check<(ExprPlanId, Ty)> {
        let locate = |e| at(e, self.doc, path);
        let (expr, ty) = expr::compile(
            expr::Scope::Rules(self.packs),
            self.plan,
            self.doc,
            env,
            source,
            expected,
            self.meter,
        )
        .map_err(locate)?;
        self.record_expression(path, expr, ty)
    }

    fn record_expression(&mut self, path: &str, expr: ExprPlan, ty: Ty) -> Check<(ExprPlanId, Ty)> {
        let locate = |e| at(e, self.doc, path);
        let id = self.plan.expr_plans.len() as ExprPlanId;
        let offset = self.meter.vm_ops as u32;
        self.meter
            .charge(BudgetKind::VmOps, expr.ops.len() as u64)
            .map_err(locate)?;
        let span = self.doc.span(path);
        // Repeating long source names in each instruction must also be bounded.
        let width = (span.pack_id.len() + span.rule.len() + 8) as u64;
        self.meter
            .charge(BudgetKind::Bytes, width * expr.ops.len() as u64)
            .map_err(locate)?;
        self.plan.source_map.insert(id, span.clone());
        for pc in offset..self.meter.vm_ops as u32 {
            self.plan.source_map.insert(0xc000_0000 + pc, span.clone());
        }
        self.plan.expr_plans.push(expr);
        Ok((id, ty))
    }

    fn typed(&mut self, env: &Env, path: &str, source: &str, expected: Ty) -> Check<ExprPlanId> {
        let (id, ty) = self.expression(env, path, source, Some(&expected))?;
        expected
            .expect_in(&ty, &self.plan.enums)
            .map_err(|e| at(e, self.doc, path))?;
        Ok(id)
    }

    fn optional(
        &mut self,
        env: &Env,
        path: &str,
        source: &Option<String>,
        ty: Ty,
    ) -> Check<Option<ExprPlanId>> {
        source
            .as_ref()
            .map(|s| self.typed(env, path, s, ty))
            .transpose()
    }

    fn fields(
        &mut self,
        env: &Env,
        path: &str,
        values: &BTreeMap<String, ExprAst>,
        expected: Option<&Params>,
    ) -> Check<BTreeMap<String, ExprPlanId>> {
        if expected.is_some_and(|types| types.keys().ne(values.keys())) {
            return Err(at(
                invalid("missing or unexpected arguments"),
                self.doc,
                path,
            ));
        }
        values
            .iter()
            .map(|(key, source)| {
                let p = format!("{path}.{key}");
                let id = if let Some(types) = expected {
                    self.typed(env, &p, source, Ty::parse(&types[key])?)?
                } else {
                    self.infer(env, &p, source)?.0
                };
                Ok((key.clone(), id))
            })
            .collect()
    }

    fn declarations(&mut self) -> Check<()> {
        let doc = self.doc;
        for name in doc.components.keys() {
            self.mark(&format!("components.{name}"));
        }
        for name in doc.scope_facets.keys() {
            self.mark(&format!("scope_facets.{name}"));
        }
        for (name, occ) in &doc.occurrences {
            let path = format!("occurrences.{name}");
            self.mark(&path);
            Env::new(&occ.fields, true).map_err(|e| at(e, doc, &path))?;
        }
        for (section, items) in [
            ("capabilities", &doc.capabilities),
            ("predicates", &doc.predicates),
        ] {
            for (name, pred) in items {
                let path = format!("{section}.{name}");
                self.mark(&path);
                if doc.capabilities.contains_key(name) && doc.predicates.contains_key(name) {
                    return Err(at(invalid("ambiguous predicate"), doc, &path));
                }
                let env = Env::new(&pred.params, false).map_err(|e| at(e, doc, &path))?;
                let (_, ty) = self.infer(&env, &format!("{path}.expr"), &pred.expr)?;
                if section == "capabilities" {
                    Ty::Bool.expect(&ty).map_err(|e| at(e, doc, &path))?;
                }
            }
        }
        for (name, point) in &doc.extension_points {
            let path = format!("extension_points.{name}");
            self.mark(&path);
            let locate = |e| at(e, doc, &path);
            let env = Env::new(&point.params, false).map_err(locate)?;
            let ret = Ty::parse(&point.returns).map_err(locate)?;
            match point.reducer.as_str() {
                "min_non_null" | "max_non_null" | "list_sorted" => {}
                "sum" if ret.numeric() => {}
                _ => return Err(locate(invalid("invalid hook reducer"))),
            }
            let mut hooks = vec![];
            for (key, src) in &point.hooks {
                if !ident(key) {
                    return Err(locate(invalid("invalid hook name")));
                }
                let expr = self.typed(&env, &format!("{path}.hooks.{key}"), src, ret.clone())?;
                hooks.push(HookImpl {
                    pack_id: doc.pack.id.clone(),
                    hook_name: key.clone(),
                    expr,
                });
            }
            self.plan
                .extension_hooks
                .insert(format!("{}.{name}", doc.pack.id), hooks);
        }
        self.indexes()
    }

    // Scheduling and publication only revisit the modified component on this
    // entity. Check the expanded plan so predicates cannot hide dependencies.
    fn check_index_filter(&self, target: CompTypeId, expr: ExprPlanId) -> Check<()> {
        use ExprOp::*;
        let plan = &self.plan.expr_plans[expr as usize];
        let schema = &self.plan.comp_schemas[&target];
        let unsupported = |message| error(ErrorCode::CompileError, message);
        for op in &plan.ops {
            match *op {
                LoadSlot(_, SlotRef::CurrentNode | SlotRef::SelfEntity) => {}
                LoadSlot(_, SlotRef::CurrentEdge) if schema.target == TargetKind::Edge => {}
                LoadSlot(..) => return Err(unsupported("unbound slot in index filter")),
                HasComp(_, _, id) | GetField(_, _, id, _) | GetEnumField(_, _, id, _)
                    if id != target =>
                {
                    return Err(unsupported(
                        "index filters can only read the target component",
                    ));
                }
                GetField(_, _, _, field) | GetEnumField(_, _, _, field) => {
                    // References can be redacted independently of writes to this
                    // row. Excluding them also rules out reads on other entities.
                    if field_type(schema, &plan.fields[usize::from(field)])?.contains_ref() {
                        return Err(unsupported(
                            "index filters cannot read reference-valued fields",
                        ));
                    }
                }
                _ => {}
            }
        }
        Ok(())
    }

    fn index_error(&mut self, error: KernelError) -> Check<()> {
        if let Some(errors) = &mut self.diagnostics {
            errors.push(error);
            Ok(())
        } else {
            Err(error)
        }
    }

    fn indexes(&mut self) -> Check<()> {
        let doc = self.doc;
        for (name, spec) in &doc.indexes {
            let path = format!("indexes.{name}");
            self.mark(&path);
            let locate = |e| at(e, doc, &path);
            let id = self.component(&spec.target_component).map_err(locate)?;
            let comp = &self.plan.comp_schemas[&id];
            let mut seen = BTreeSet::new();
            if spec.order_by.is_empty() {
                return Err(locate(invalid("empty index order")));
            }
            for (i, key) in spec.order_by.iter().enumerate() {
                if !seen.insert(key)
                    || (key == "entity_id" && i + 1 != spec.order_by.len())
                    || (key != "entity_id"
                        && comp
                            .fields
                            .get(key)
                            .is_none_or(|f| f.ty.contains("record(") || f.ty.contains("map(")))
                {
                    return Err(at(
                        invalid(format!("invalid order field {key}")),
                        doc,
                        &format!("{path}.order_by.{i}"),
                    ));
                }
            }
            let mut env = Env::default();
            env.index = Some(id);
            let filter_path = format!("{path}.where");
            let filter_expr = self.optional(&env, &filter_path, &spec.filter_expr, Ty::Bool)?;
            if let Some(expr) = filter_expr {
                if let Err(e) = self.check_index_filter(id, expr) {
                    self.index_error(at(e, doc, &filter_path))?;
                }
            }
            self.plan.indexes.insert(
                format!("{}.{name}", doc.pack.id),
                CompiledIndexSpec {
                    target_component: id,
                    filter_expr,
                    order_by: spec.order_by.clone(),
                },
            );
        }
        for (name, spec) in &doc.search_indexes {
            let path = format!("search_indexes.{name}");
            self.mark(&path);
            let locate = |e| at(e, doc, &path);
            // Both kinds share the qualified index name in the store and outbox.
            if doc.indexes.contains_key(name) {
                self.index_error(locate(invalid(format!(
                    "search index {name} conflicts with ordered index of the same name"
                ))))?;
            }
            let id = self.component(&spec.target_component).map_err(locate)?;
            if !spec.scope_partitioned || spec.fields.is_empty() || spec.analyzers.is_empty() {
                return Err(locate(invalid(
                    "expected partitioned search with fields and analyzers",
                )));
            }
            let mut seen = BTreeSet::new();
            for key in &spec.fields {
                let ty = field_type(&self.plan.comp_schemas[&id], key).map_err(locate)?;
                if !seen.insert(key)
                    || ![Ty::Str, Ty::List(Box::new(Ty::Str))].contains(ty.required())
                {
                    return Err(locate(invalid(format!("invalid text field {key}"))));
                }
            }
            self.plan.search_indexes.insert(
                format!("{}.{name}", doc.pack.id),
                CompiledSearchSpec {
                    target_component: id,
                    fields: spec.fields.clone(),
                    analyzers: spec.analyzers.clone(),
                    scope_partitioned: spec.scope_partitioned,
                },
            );
        }
        Ok(())
    }
}
