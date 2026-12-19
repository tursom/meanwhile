use super::*;

impl Lower<'_, '_> {
    pub(super) fn index(&self, name: &str) -> Check<String> {
        self.packs
            .resolve(self.doc, name, |d, n| d.indexes.contains_key(n))
    }

    pub(super) fn queries(&mut self) -> Check<()> {
        let doc = self.doc;
        for (kind, items) in [("queries", &doc.queries), ("views", &doc.views)] {
            for (name, spec) in items {
                let path = format!("{kind}.{name}");
                self.mark(&path);
                if doc.queries.contains_key(name) && doc.views.contains_key(name) {
                    return Err(at(invalid("ambiguous query or view"), doc, &path));
                }
                let env = Env::new(&spec.params, false).map_err(|e| at(e, doc, &path))?;
                let mut body = vec![];
                for (i, stmt) in spec.body.iter().enumerate() {
                    let p = format!("{path}.body.{i}");
                    self.mark(&p);
                    body.push(
                        self.query_stmt(&env, &p, stmt)
                            .map_err(|e| at(e, doc, &p))?,
                    );
                }
                let guide = self.view_guide(&path, spec.guide.as_ref())?;
                let table = if kind == "queries" {
                    &mut self.plan.queries
                } else {
                    &mut self.plan.views
                };
                table.insert(
                    format!("{}.{name}", doc.pack.id),
                    QueryPlan {
                        guide,
                        params: spec.params.clone(),
                        body,
                    },
                );
            }
        }
        Ok(())
    }

    fn query_stmt(
        &mut self,
        env: &Env,
        path: &str,
        stmt: &QueryStmt,
    ) -> Check<QueryStmt<ExprPlanId, GraphSpecId>> {
        use QueryStmt::*;
        let p = |field| format!("{path}.{field}");
        Ok(match stmt {
            IndexMin {
                index,
                prefix,
                gt,
                lte,
            }
            | IndexRange {
                index,
                prefix,
                gt,
                lte,
                ..
            } => {
                let index = self.index(index)?;
                let spec = &self.plan.indexes[&index];
                let comp = &self.plan.comp_schemas[&spec.target_component];
                let keys: Vec<_> = spec.order_by.iter().filter(|k| *k != "entity_id").collect();
                if prefix.len() > keys.len()
                    || (prefix.len() == keys.len() && (gt.is_some() || lte.is_some()))
                {
                    return Err(invalid("index prefix or bounds exceed key length"));
                }
                let types = keys
                    .iter()
                    .take(prefix.len() + 1)
                    .map(|k| field_type(comp, k))
                    .collect::<Check<Vec<_>>>()?;
                let prefix = prefix
                    .iter()
                    .enumerate()
                    .map(|(i, src)| {
                        self.typed(env, &format!("{path}.prefix.{i}"), src, types[i].clone())
                    })
                    .collect::<Check<Vec<_>>>()?;
                let next = types.get(prefix.len()).cloned().unwrap_or(Ty::Null);
                let gt = self.optional(env, &p("gt"), gt, next.clone())?;
                let lte = self.optional(env, &p("lte"), lte, next)?;
                if let IndexRange { limit, .. } = stmt {
                    IndexRange {
                        index,
                        prefix,
                        gt,
                        lte,
                        limit: *limit,
                    }
                } else {
                    IndexMin {
                        index,
                        prefix,
                        gt,
                        lte,
                    }
                }
            }
            TextSearch {
                index,
                query,
                limit,
            }
            | SemanticSearch {
                index,
                query,
                limit,
            } => {
                let index = self
                    .packs
                    .resolve(self.doc, index, |d, n| d.search_indexes.contains_key(n))?;
                let query = self.typed(env, &p("query"), query, Ty::Str)?;
                if matches!(stmt, TextSearch { .. }) {
                    TextSearch {
                        index,
                        query,
                        limit: *limit,
                    }
                } else {
                    SemanticSearch {
                        index,
                        query,
                        limit: *limit,
                    }
                }
            }
            GraphOp { seed, graph } => GraphOp {
                seed: self.optional(env, &p("seed"), seed, Ty::Ref(TargetKind::Node))?,
                graph: self.graph(&p("graph"), graph)?,
            },
            ExpandOverlay {
                evidence_ref,
                required_comps,
            } => {
                let required_comps = required_comps
                    .iter()
                    .map(|name| {
                        let full = self.packs.component(self.doc, name)?;
                        if !self.plan.comp_schemas[&self.plan.comp_by_name[&full]].ephemeral {
                            return Err(invalid("overlay requires ephemeral components"));
                        }
                        Ok(full)
                    })
                    .collect::<Check<_>>()?;
                ExpandOverlay {
                    evidence_ref: self.typed(env, &p("evidence_ref"), evidence_ref, Ty::Str)?,
                    required_comps,
                }
            }
            Project {
                filter_expr,
                fields,
            } => Project {
                filter_expr: self.optional(env, &p("where"), filter_expr, Ty::Bool)?,
                fields: self.fields(env, &p("fields"), fields, None)?,
            },
        })
    }
}
