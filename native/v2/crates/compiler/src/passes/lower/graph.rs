use super::*;

fn score(value: &Value) -> Check<Ty> {
    match value {
        Value::Int(_) => Ok(Ty::Int),
        Value::Float(_) => Ok(Ty::Float),
        Value::Decimal(_) => Ok(Ty::Decimal),
        Value::Rational(_) => Ok(Ty::Rational),
        _ => Err(invalid("graph score must be numeric")),
    }
}

impl Lower<'_, '_> {
    fn edge_component(&self, name: &str) -> Check<CompTypeId> {
        let id = self.component(name)?;
        if self.plan.comp_schemas[&id].target == TargetKind::Node {
            return Err(invalid(format!("node component in edge filter: {name}")));
        }
        Ok(id)
    }

    fn filter(
        &self,
        filter: &FilterAst,
        guard: &Option<String>,
    ) -> Check<(EdgeFilter, Option<String>)> {
        let primary_comp = filter
            .primary_comp
            .as_deref()
            .map(|name| self.edge_component(name))
            .transpose()?;
        if primary_comp.is_some_and(|id| !self.plan.comp_schemas[&id].edge_index) {
            return Err(invalid("primary edge filter requires edge_index"));
        }
        let mut out = EdgeFilter {
            primary_comp,
            ..Default::default()
        };
        let mut tests = vec![];
        // A mask cannot represent high IDs. Preserve them as read-only tests.
        // For OR, lower the entire disjunction or the mask would drop hits.
        for name in &filter.required_all {
            if !out.required_all.insert(self.edge_component(name)?) {
                tests.push(format!("has(edge, {name})"));
            }
        }
        if !filter.required_any.is_empty() {
            let mut bits = CompBitset::default();
            let mut fits = true;
            for name in &filter.required_any {
                fits &= bits.insert(self.edge_component(name)?);
            }
            if fits {
                out.required_any = Some(bits);
            } else {
                let or = filter
                    .required_any
                    .iter()
                    .map(|s| format!("has(edge, {s})"))
                    .collect::<Vec<_>>()
                    .join(" or ");
                tests.push(format!("({or})"));
            }
        }
        if let Some(guard) = guard {
            tests.push(format!("({guard})"));
        }
        Ok((out, (!tests.is_empty()).then(|| tests.join(" and "))))
    }

    pub(super) fn graph(&mut self, path: &str, graph: &GraphAst) -> Check<GraphSpecId> {
        use GraphAst::*;
        let (direction, filter, guard) = match graph {
            Neighbors {
                direction,
                edge_filter,
                edge_guard,
                ..
            }
            | Aggregate {
                direction,
                edge_filter,
                edge_guard,
                ..
            }
            | ShortestPath {
                direction,
                edge_filter,
                edge_guard,
                ..
            }
            | Propagate {
                direction,
                edge_filter,
                edge_guard,
                ..
            }
            | Traverse {
                direction,
                edge_filter,
                edge_guard,
                ..
            } => (*direction, edge_filter, edge_guard),
        };
        let doc = self.doc;
        let p = |key| format!("{path}.{key}");
        let locate = |e| at(e, doc, path);
        let (edge_filter, guard) = self
            .filter(filter, guard)
            .map_err(|e| at(e, doc, &p("edge_filter")))?;
        let mut env = Env::default();
        env.acc = match graph {
            Propagate { threshold, .. } => Some(score(threshold).map_err(locate)?),
            ShortestPath { max_cost, .. } => {
                max_cost.as_ref().map(score).transpose().map_err(locate)?
            }
            _ => None,
        };
        let first = self.plan.expr_plans.len();
        let edge_guard = self.optional(&env, &p("edge_guard"), &guard, Ty::Bool)?;
        let spec = match graph {
            Neighbors {
                node_filter, limit, ..
            } => GraphOpSpec::Neighbors {
                direction,
                edge_filter,
                edge_guard,
                node_filter: self.optional(&env, &p("node_filter"), node_filter, Ty::Bool)?,
                limit: *limit,
            },
            Aggregate {
                value_expr,
                reducer,
                limit,
                ..
            } => {
                let (value_expr, ty) = self.infer(&env, &p("value_expr"), value_expr)?;
                match reducer {
                    AggregateKind::Any | AggregateKind::All => {
                        Ty::Bool.expect(&ty).map_err(locate)?
                    }
                    AggregateKind::Sum if !ty.numeric() => {
                        return Err(locate(invalid("numeric sum required")))
                    }
                    _ => {}
                }
                GraphOpSpec::Aggregate {
                    direction,
                    edge_filter,
                    edge_guard,
                    value_expr,
                    reducer: *reducer,
                    limit: *limit,
                }
            }
            ShortestPath {
                cost_expr,
                target_filter,
                max_cost,
                budget,
                ..
            } => {
                let (cost_expr, ty) = self.infer(&env, &p("cost_expr"), cost_expr)?;
                if !ty.numeric() || env.acc.as_ref().is_some_and(|a| a != &ty) {
                    return Err(at(invalid("incompatible cost type"), doc, &p("cost_expr")));
                }
                GraphOpSpec::ShortestPath {
                    direction,
                    edge_filter,
                    edge_guard,
                    cost_expr,
                    target_filter: self.optional(
                        &env,
                        &p("target_filter"),
                        target_filter,
                        Ty::Bool,
                    )?,
                    max_cost: max_cost.clone(),
                    budget: *budget,
                }
            }
            Propagate {
                hop_step,
                threshold,
                merge,
                cycle,
                budget,
                ..
            } => GraphOpSpec::Propagate {
                direction,
                edge_filter,
                edge_guard,
                hop_step: self.typed(&env, &p("hop_step"), hop_step, score(threshold)?)?,
                threshold: threshold.clone(),
                merge: *merge,
                cycle: *cycle,
                budget: *budget,
            },
            Traverse {
                node_filter,
                overlay_ref_comp,
                max_depth,
                budget,
                ..
            } => {
                let overlay_ref_comp = overlay_ref_comp
                    .as_ref()
                    .map(|(name, key)| {
                        let id = self.component(name)?;
                        let comp = &self.plan.comp_schemas[&id];
                        Ty::Ref(comp.target).expect(&Ty::Ref(TargetKind::Node))?;
                        Ty::Str.expect(field_type(comp, key)?.required())?;
                        Ok((id, key.clone()))
                    })
                    .transpose()
                    .map_err(locate)?;
                GraphOpSpec::Traverse {
                    direction,
                    edge_filter,
                    edge_guard,
                    node_filter: self.optional(&env, &p("node_filter"), node_filter, Ty::Bool)?,
                    overlay_ref_comp,
                    max_depth: *max_depth,
                    budget: *budget,
                }
            }
        };
        for plan in &self.plan.expr_plans[first..] {
            access::graph_slots(plan).map_err(locate)?;
        }
        let id = self.plan.graph_specs.len() as GraphSpecId;
        self.plan
            .source_map
            .insert(0x4000_0000 + id, doc.span(path));
        self.plan.graph_specs.push(spec);
        Ok(id)
    }
}
