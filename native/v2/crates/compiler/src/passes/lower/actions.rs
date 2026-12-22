use super::*;

type Statement = ActionStmt<ExprPlanId, CompTypeId, GraphSpecId>;

// A projection is safe only if the selector tested this very snapshot and
// routes each variant to its own block. Reconstruct the expected selector
// from the leading lets; never trust a source frontend or an arm index alone.
fn payload_arms(selector: &str, arms: &[Vec<ActionStmt>]) -> Check<usize> {
    use std::fmt::Write;
    let mut expected = String::new();
    let mut snapshot = None;
    let mut count = 0;
    for (i, arm) in arms.iter().enumerate() {
        let Some(ActionStmt::Let { name, value }) = arm.first() else {
            continue;
        };
        if !value.trim_start().starts_with("__mw_payload") {
            continue;
        }
        let tokens = expr::expression_tokens(value).map_err(|e| *e)?;
        let ["__mw_payload", "(", subject, ",", key, ")"] = tokens.as_slice() else {
            continue;
        };
        if i != count || !ident(subject) || !ident(name) || !key.starts_with(['\'', '"']) {
            return Err(invalid("invalid match payload binding"));
        }
        if let Some(prev) = snapshot {
            if prev != *subject {
                return Err(invalid("match payload must use the selected snapshot"));
            }
        } else {
            snapshot = Some(*subject);
            write!(expected, "__mw_match({subject}").unwrap();
        }
        write!(
            expected,
            ", __mw_case(__mw_variant({key}, \"{name}\")), {i}"
        )
        .unwrap();
        count += 1;
    }
    if count != 0 {
        if arms.len() == count + 1 {
            write!(expected, ", __mw_case(), {count}").unwrap();
        }
        expected.push(')');
        let mut actual = selector.to_owned();
        expr::normalize(&mut expected)?;
        expr::normalize(&mut actual)?;
        if actual != expected || arms.len() > count + 1 {
            return Err(invalid("match payload does not correspond to selector"));
        }
    }
    Ok(count)
}

impl<'a> Lower<'a, '_> {
    fn occurrence(&self, name: &str) -> Check<(String, &'a Params)> {
        let full = self
            .packs
            .resolve(self.doc, name, |d, n| d.occurrences.contains_key(n))?;
        let (owner, key) = full.rsplit_once('.').unwrap();
        let params = &self.packs.docs[owner].occurrences[key].fields;
        Ok((full, params))
    }

    fn hook(&self, name: &str) -> Check<(String, &'a ExtensionPoint)> {
        let full = self
            .packs
            .resolve(self.doc, name, |d, n| d.extension_points.contains_key(n))?;
        let (owner, key) = full.rsplit_once('.').unwrap();
        let point = &self.packs.docs[owner].extension_points[key];
        Ok((full, point))
    }

    pub(super) fn actions(&mut self) -> Check<()> {
        let doc = self.doc;
        for (name, spec) in &doc.actions {
            let path = format!("actions.{name}");
            self.mark(&path);
            let env = Env::new(&spec.params, false).map_err(|e| at(e, doc, &path))?;
            let guards = spec
                .guards
                .iter()
                .enumerate()
                .map(|(i, src)| self.typed(&env, &format!("{path}.guards.{i}"), src, Ty::Bool))
                .collect::<Check<_>>()?;
            let body = self.body(env, &path, &spec.body)?;
            let guide = self.action_guide(&path, spec.guide.as_ref())?;
            self.plan.actions.insert(
                format!("{}.{name}", doc.pack.id),
                ActionPlan {
                    guide,
                    params: spec.params.clone(),
                    required_perm: spec.required_perm,
                    guards,
                    body,
                },
            );
        }
        for (i, spec) in doc.reactions.iter().enumerate() {
            let path = format!("reactions.{i}");
            self.mark(&path);
            let locate = |e| at(e, doc, &path);
            let (on, params) = self.occurrence(&spec.on).map_err(locate)?;
            let env = Env::new(params, true).map_err(locate)?;
            let filter_expr =
                self.optional(&env, &format!("{path}.where"), &spec.filter_expr, Ty::Bool)?;
            self.on = Some(on.clone());
            let body = self.body(env, &path, &spec.body)?;
            self.plan
                .reactions_by_occ
                .entry(on.clone())
                .or_default()
                .push(ReactionPlan {
                    on,
                    filter_expr,
                    body,
                });
        }
        Ok(())
    }

    fn body(&mut self, env: Env, base: &str, body: &[ActionStmt]) -> Check<Vec<Statement>> {
        self.block(env, &format!("{base}.body"), body, false)
    }

    fn block(
        &mut self,
        mut env: Env,
        base: &str,
        body: &[ActionStmt],
        bind_payload: bool,
    ) -> Check<Vec<Statement>> {
        let mut out = Vec::with_capacity(body.len());
        for (i, stmt) in body.iter().enumerate() {
            let path = format!("{base}.{i}");
            self.mark(&path);
            let lowered = self
                .statement(&mut env, &path, stmt, bind_payload && i == 0)
                .map_err(|e| at(e, self.doc, &path))?;
            // Initializers see only earlier statements. Nested bodies own their
            // environment, so their appended slots cannot escape the loop.
            let binding = match stmt {
                ActionStmt::CreateNode { bind, .. } => bind.as_ref().map(|n| (n, TargetKind::Node)),
                ActionStmt::CreateEdge { bind, .. } => bind.as_ref().map(|n| (n, TargetKind::Edge)),
                _ => None,
            };
            if let Some((name, kind)) = binding {
                env.bind_local(name, Ty::Ref(kind))
                    .map_err(|e| at(e, self.doc, &format!("{path}.bind")))?;
            }
            out.push(lowered);
        }
        Ok(out)
    }

    fn initial_components(
        &mut self,
        env: &Env,
        path: &str,
        kind: TargetKind,
        components: &BTreeMap<CompRef, BTreeMap<String, ExprAst>>,
    ) -> Check<BTreeMap<CompTypeId, BTreeMap<String, ExprPlanId>>> {
        if kind == TargetKind::Edge && components.is_empty() {
            return Err(at(
                invalid("edge requires at least one component"),
                self.doc,
                path,
            ));
        }
        let mut out = BTreeMap::new();
        for (name, fields) in components {
            let base = format!("{path}.{name}");
            let locate = |e| at(e, self.doc, &base);
            let id = self.component(name).map_err(locate)?;
            if out.contains_key(&id) {
                return Err(locate(invalid(format!("duplicate component {name}"))));
            }
            let comp = &self.plan.comp_schemas[&id];
            Ty::Ref(comp.target)
                .expect(&Ty::Ref(kind))
                .map_err(locate)?;
            // Runtime materializes defaults on first attachment, including explicit nulls.
            for (key, spec) in &comp.fields {
                if spec.default.is_none() && !fields.contains_key(key) {
                    return Err(locate(invalid(format!("missing required field {key}"))));
                }
            }
            out.insert(id, self.component_fields(env, &base, id, fields)?);
        }
        Ok(out)
    }

    fn component_fields(
        &mut self,
        env: &Env,
        path: &str,
        id: CompTypeId,
        fields: &BTreeMap<String, ExprAst>,
    ) -> Check<BTreeMap<String, ExprPlanId>> {
        fields
            .iter()
            .map(|(key, source)| {
                let field_path = format!("{path}.{key}");
                let ty = field_type(&self.plan.comp_schemas[&id], key)
                    .map_err(|e| at(e, self.doc, &field_path))?;
                Ok((key.clone(), self.typed(env, &field_path, source, ty)?))
            })
            .collect()
    }

    fn statement(
        &mut self,
        env: &mut Env,
        path: &str,
        stmt: &ActionStmt,
        bind_payload: bool,
    ) -> Check<Statement> {
        use ActionStmt::*;
        let p = |key: &str| format!("{path}.{key}");
        let node = Ty::Ref(TargetKind::Node);
        Ok(match stmt {
            Guard { expr } => Guard {
                expr: self.typed(env, &p("expr"), expr, Ty::Bool)?,
            },
            Require { expr, reason } => Require {
                expr: self.typed(env, &p("expr"), expr, Ty::Bool)?,
                reason: reason.clone(),
            },
            Let { name, value } => {
                let (value, ty) = if bind_payload {
                    let (plan, ty) = expr::compile_payload(
                        expr::Scope::Rules(self.packs),
                        self.plan,
                        self.doc,
                        env,
                        value,
                        None,
                        self.meter,
                    )?;
                    self.record_expression(&p("value"), plan, ty)?
                } else {
                    self.infer(env, &p("value"), value)?
                };
                env.bind_local(name, ty)
                    .map_err(|e| at(e, self.doc, &p("name")))?;
                Let {
                    name: name.clone(),
                    value,
                }
            }
            Match { selector, arms } => {
                let bindings = payload_arms(selector, arms)?;
                let selector = self.typed(env, &p("selector"), selector, Ty::Int)?;
                let arms = arms
                    .iter()
                    .enumerate()
                    .map(|(index, arm)| {
                        self.block(
                            env.clone(),
                            &format!("{path}.arms.{index}"),
                            arm,
                            index < bindings,
                        )
                    })
                    .collect::<Check<_>>()?;
                Match { selector, arms }
            }
            Random { name, low, high } => {
                let low = self.typed(env, &p("low"), low, Ty::Int)?;
                let high = self.typed(env, &p("high"), high, Ty::Int)?;
                env.bind_local(name, Ty::Int)
                    .map_err(|e| at(e, self.doc, &p("name")))?;
                Random {
                    name: name.clone(),
                    low,
                    high,
                }
            }
            Claim {
                target,
                path: claim,
            } => {
                if claim.iter().any(String::is_empty) {
                    return Err(invalid("empty claim segment"));
                }
                Claim {
                    target: self.typed(env, &p("target"), target, Ty::Ref(TargetKind::Any))?,
                    path: claim.clone(),
                }
            }
            CreateNode {
                id,
                bind,
                components,
            } => CreateNode {
                id: self.typed(env, &p("id"), id, Ty::Str)?,
                bind: bind.clone(),
                components: self.initial_components(
                    env,
                    &p("components"),
                    TargetKind::Node,
                    components,
                )?,
            },
            CreateEdge {
                id,
                bind,
                from,
                to,
                components,
            } => CreateEdge {
                id: self.typed(env, &p("id"), id, Ty::Str)?,
                bind: bind.clone(),
                from: self.typed(env, &p("from"), from, node.clone())?,
                to: self.typed(env, &p("to"), to, node)?,
                components: self.initial_components(
                    env,
                    &p("components"),
                    TargetKind::Edge,
                    components,
                )?,
            },
            DeleteNode { target } => DeleteNode {
                target: self.typed(env, &p("target"), target, node)?,
            },
            DeleteEdge { target } => DeleteEdge {
                target: self.typed(env, &p("target"), target, Ty::Ref(TargetKind::Edge))?,
            },
            Patch {
                target,
                component,
                fields,
            } => {
                let id = self.component(component)?;
                let comp = &self.plan.comp_schemas[&id];
                let kind = Ty::Ref(comp.target);
                // A patch can update an existing component. Only the runtime
                // knows whether this is a first attachment requiring all keys.
                Patch {
                    component: id,
                    target: self.typed(env, &p("target"), target, kind)?,
                    fields: self.component_fields(env, &p("fields"), id, fields)?,
                }
            }
            SetField {
                target,
                component,
                field,
                value,
            } => {
                let id = self.component(component)?;
                let comp = &self.plan.comp_schemas[&id];
                let mut path = field.split('.');
                let mut ty = field_type(comp, path.next().unwrap())?;
                for key in path {
                    ty = schema::member_type(self.plan, &ty, key)?;
                }
                SetField {
                    component: id,
                    field: field.clone(),
                    target: self.typed(env, &p("target"), target, Ty::Ref(comp.target))?,
                    value: self.typed(env, &p("value"), value, ty)?,
                }
            }
            Transfer {
                from,
                to,
                component,
                field,
                amount,
            } => {
                let id = self.component(component)?;
                let comp = &self.plan.comp_schemas[&id];
                let ty = field_type(comp, field)?;
                if !ty.numeric() {
                    return Err(invalid("transfer requires a numeric field"));
                }
                let kind = Ty::Ref(comp.target);
                Transfer {
                    component: id,
                    field: field.clone(),
                    from: self.typed(env, &p("from"), from, kind.clone())?,
                    to: self.typed(env, &p("to"), to, kind)?,
                    amount: self.typed(env, &p("amount"), amount, ty)?,
                }
            }
            Emit { occurrence, fields } => {
                let (occurrence, params) = self.occurrence(occurrence)?;
                if let Some(on) = &self.on {
                    self.routes
                        .insert((on.clone(), occurrence.clone()), self.doc.span(path));
                }
                Emit {
                    occurrence,
                    fields: self.fields(env, &p("fields"), fields, Some(params))?,
                }
            }
            StepLoop {
                index,
                clock,
                target,
                component,
                field,
                max_steps,
                hook,
                body,
            } => {
                let id = self.component(component)?;
                let comp = &self.plan.comp_schemas[&id];
                Ty::Ref(comp.target).expect(&node)?;
                Ty::Int.expect(&field_type(comp, field)?)?;
                let index = self.index(index)?;
                let spec = &self.plan.indexes[&index];
                let indexed = &self.plan.comp_schemas[&spec.target_component];
                let [prefix, key, ..] = spec.order_by.as_slice() else {
                    return Err(invalid(
                        "step index requires a clock prefix and an integer key",
                    ));
                };
                field_type(indexed, prefix)?.expect(&node)?;
                Ty::Int.expect(&field_type(indexed, key)?)?;
                let hook = hook
                    .as_deref()
                    .map(|name| {
                        let (full, point) = self.hook(name)?;
                        if point.reducer != "min_non_null" || point.params.len() != 3 {
                            return Err(invalid("invalid step hook signature"));
                        }
                        for (param, arg) in
                            point.params.values().zip([node.clone(), Ty::Int, Ty::Int])
                        {
                            Ty::parse(param)?.expect(&arg)?;
                        }
                        Ty::Optional(Box::new(Ty::Int)).expect(&Ty::parse(&point.returns)?)?;
                        Ok(full)
                    })
                    .transpose()?;
                StepLoop {
                    index,
                    component: id,
                    field: field.clone(),
                    hook,
                    max_steps: *max_steps,
                    clock: self.typed(env, &p("clock"), clock, node)?,
                    target: self.typed(env, &p("target"), target, Ty::Int)?,
                    body: self.body(env.step()?, path, body)?,
                }
            }
            YieldBoundary => YieldBoundary,
            ForEach {
                seed,
                graph,
                limit,
                body,
            } => ForEach {
                seed: self.typed(env, &p("seed"), seed, node)?,
                graph: self.graph(&p("graph"), graph)?,
                limit: *limit,
                body: self.body(env.with_node(), path, body)?,
            },
            ForEachEdge {
                seed,
                direction,
                component,
                bind,
                scan,
                limit,
                body,
            } => {
                let id = self
                    .component(component)
                    .map_err(|e| at(e, self.doc, &p("component")))?;
                let schema = &self.plan.comp_schemas[&id];
                if schema.target == TargetKind::Node || !schema.edge_index {
                    return Err(at(
                        invalid("edge loop requires an indexed edge component"),
                        self.doc,
                        &p("component"),
                    ));
                }
                let seed = self.typed(env, &p("seed"), seed, node)?;
                let mut inner = env.clone();
                inner
                    .bind_local(bind, Ty::Ref(TargetKind::Edge))
                    .map_err(|e| at(e, self.doc, &p("bind")))?;
                ForEachEdge {
                    seed,
                    direction: *direction,
                    component: id,
                    bind: bind.clone(),
                    scan: *scan,
                    limit: *limit,
                    body: self.body(inner, path, body)?,
                }
            }
            ReduceHooks {
                hook,
                args,
                reducer,
            } => {
                let (hook, point) = self.hook(hook)?;
                if reducer != &point.reducer {
                    return Err(invalid("hook reducer mismatch"));
                }
                ReduceHooks {
                    hook,
                    args: self.fields(env, &p("args"), args, Some(&point.params))?,
                    reducer: reducer.clone(),
                }
            }
            Deliver { channel, fields } => Deliver {
                channel: channel.clone(),
                fields: self.fields(env, &p("fields"), fields, None)?,
            },
            Bridge { bridge, fields } => Bridge {
                bridge: bridge.clone(),
                fields: self.fields(env, &p("fields"), fields, None)?,
            },
            Barrier {
                kind,
                reason,
                fields,
            } => Barrier {
                kind: *kind,
                reason: reason.clone(),
                fields: self.fields(env, &p("fields"), fields, None)?,
            },
        })
    }
}

// An emit chain has no local iteration bound, even if the emission itself
// sits in a bounded body. Reject recursive routes, including indirect ones.
pub(super) fn check_cycles(routes: &BTreeMap<(String, String), SourceSpan>) -> Check<()> {
    let mut edges = BTreeMap::<&str, BTreeSet<&str>>::new();
    for (from, to) in routes.keys() {
        edges.entry(from).or_default().insert(to);
        edges.entry(to).or_default();
    }
    dag::topo(&edges).map_err(|edge| {
        let mut err = error(
            ErrorCode::CycleDetected,
            format!("recursive reaction {} -> {}", edge.0, edge.1),
        );
        err.span = routes.get(&(edge.0.to_owned(), edge.1.to_owned())).cloned();
        err
    })?;
    Ok(())
}
