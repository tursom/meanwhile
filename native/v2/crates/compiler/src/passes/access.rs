//! Check resource and write boundaries before lowering expressions. Neither an
//! ignored result nor an unreachable branch can hide an invalid operation.
use super::*;

// Canonical serialization is recursive too. Check the AST even on the cache
// path, before invoking the serializer on programmatically constructed input.
pub(super) fn check_depth(doc: &BlueprintDoc) -> Check<()> {
    fn body(stmts: &[ActionStmt], depth: usize) -> Check<()> {
        if depth > 32 {
            return Err(error(ErrorCode::BudgetExceeded, "statement nesting limit"));
        }
        for stmt in stmts {
            if let ActionStmt::StepLoop { body: inner, .. }
            | ActionStmt::ForEach { body: inner, .. }
            | ActionStmt::ForEachEdge { body: inner, .. } = stmt
            {
                body(inner, depth + 1)?;
            } else if let ActionStmt::Match { arms, .. } = stmt {
                for arm in arms {
                    body(arm, depth + 1)?;
                }
            }
        }
        Ok(())
    }
    for (key, spec) in &doc.actions {
        body(&spec.body, 0).map_err(|e| at(e, doc, &format!("actions.{key}")))?;
    }
    for (i, spec) in doc.reactions.iter().enumerate() {
        body(&spec.body, 0).map_err(|e| at(e, doc, &format!("reactions.{i}")))?;
    }
    Ok(())
}

fn bound(n: u32, max: u32) -> Check<()> {
    if n == 0 || n > max {
        return Err(error(
            ErrorCode::BudgetExceeded,
            format!("expected limit from 1 through {max}, got {n}"),
        ));
    }
    Ok(())
}

#[derive(Default)]
pub(super) struct FilterUsage {
    pub any: BTreeSet<String>,
    pub all: BTreeSet<String>,
}

fn check_graph_budget(doc: &BlueprintDoc, path: &str, g: &GraphAst) -> Check<()> {
    use GraphAst::*;
    let hard = BudgetLimit::default();
    let budget = match g {
        Neighbors { limit, .. } | Aggregate { limit, .. } => {
            return bound(*limit, hard.max_nodes).map_err(|e| at(e, doc, &format!("{path}.limit")))
        }
        ShortestPath { budget, .. } | Propagate { budget, .. } => budget,
        Traverse {
            max_depth, budget, ..
        } => {
            bound(*max_depth, hard.max_hops)
                .map_err(|e| at(e, doc, &format!("{path}.max_depth")))?;
            budget
        }
    };
    let mut meter = BudgetMeter::new(hard);
    use BudgetKind::*;
    for (field, kind, n) in [
        ("max_vm_ops", VmOps, budget.max_vm_ops),
        ("max_scans", Scans, budget.max_scans),
        ("max_hops", Hops, budget.max_hops.into()),
        ("max_frontier", Frontier, budget.max_frontier.into()),
        ("max_nodes", Nodes, budget.max_nodes.into()),
        ("max_steps", Steps, budget.max_steps.into()),
        ("max_bytes", Bytes, budget.max_bytes as u64),
    ] {
        meter
            .charge(kind, n)
            .map_err(|e| at(e, doc, &format!("{path}.budget.{field}")))?;
    }
    Ok(())
}

pub(super) fn graph_slots(expr: &ExprPlan) -> Check<()> {
    // Compute only supplies the entity pair and accumulator. Check the emitted
    // instructions too, including inlined predicates and short-circuit arms.
    for op in &expr.ops {
        if matches!(op, ExprOp::Collect { .. }) {
            return Err(error(
                ErrorCode::CompileError,
                "collection scans are unavailable inside graph operators",
            ));
        }
        if matches!(
            op,
            ExprOp::LoadSlot(
                _,
                SlotRef::Param(_) | SlotRef::EventField(_) | SlotRef::Local(_)
            )
        ) {
            return Err(error(
                ErrorCode::CompileError,
                "external slot in graph expression",
            ));
        }
    }
    Ok(())
}

struct Validator<'a> {
    doc: &'a BlueprintDoc,
    packs: &'a Packages<'a>,
    filters: &'a mut FilterUsage,
}

impl Validator<'_> {
    fn writable(&self, component: &str) -> Check<()> {
        let full = self.packs.component(self.doc, component)?;
        let (owner, local) = full.rsplit_once('.').unwrap();
        if self.packs.docs[owner].components[local].ephemeral {
            return Err(error(
                ErrorCode::EphemeralWriteForbidden,
                format!("write to ephemeral component {full}"),
            ));
        }
        Ok(())
    }

    fn graph(&mut self, path: &str, g: &GraphAst) -> Check<()> {
        use GraphAst::*;
        check_graph_budget(self.doc, path, g)?;
        let filter = match g {
            Neighbors { edge_filter, .. }
            | Aggregate { edge_filter, .. }
            | ShortestPath { edge_filter, .. }
            | Propagate { edge_filter, .. }
            | Traverse { edge_filter, .. } => edge_filter,
        };
        for (refs, used) in [
            (&filter.required_any, &mut self.filters.any),
            (&filter.required_all, &mut self.filters.all),
        ] {
            for name in refs {
                let full = self
                    .packs
                    .component(self.doc, name)
                    .map_err(|e| at(e, self.doc, &format!("{path}.edge_filter")))?;
                used.insert(full);
            }
        }
        Ok(())
    }

    fn body(&mut self, base: &str, body: &[ActionStmt]) -> Check<()> {
        use ActionStmt::*;
        let doc = self.doc;
        let hard = BudgetLimit::default();
        for (i, stmt) in body.iter().enumerate() {
            let path = format!("{base}.{i}");
            let locate = |err| at(err, doc, &path);
            match stmt {
                Match { arms, .. } => {
                    if arms.is_empty() {
                        return Err(locate(invalid("match requires at least one arm")));
                    }
                    for (index, arm) in arms.iter().enumerate() {
                        self.body(&format!("{path}.arms.{index}"), arm)?;
                    }
                }
                StepLoop { max_steps, .. } => {
                    let steps = max_steps.ok_or_else(|| locate(invalid("missing max_steps")))?;
                    bound(steps, hard.max_steps)
                        .map_err(|e| at(e, doc, &format!("{path}.max_steps")))?;
                }
                ForEachEdge { scan, limit, .. } => {
                    bound(*scan, hard.max_scans.min(u32::MAX as u64) as u32)
                        .map_err(|e| at(e, doc, &format!("{path}.scan")))?;
                    bound(*limit, hard.max_nodes)
                        .map_err(|e| at(e, doc, &format!("{path}.limit")))?;
                }
                ForEach {
                    graph: g, limit, ..
                } => {
                    bound(*limit, hard.max_nodes)
                        .map_err(|e| at(e, doc, &format!("{path}.limit")))?;
                    self.graph(&format!("{path}.graph"), g)?;
                }
                _ => {}
            }
            match stmt {
                Patch { component, .. }
                | SetField { component, .. }
                | Transfer { component, .. }
                | StepLoop { component, .. } => self.writable(component).map_err(locate)?,
                CreateNode { components, .. } | CreateEdge { components, .. } => {
                    for name in components.keys() {
                        self.writable(name)
                            .map_err(|e| at(e, doc, &format!("{path}.components.{name}")))?;
                    }
                }
                _ => {}
            }
            if let StepLoop { body, .. } | ForEach { body, .. } | ForEachEdge { body, .. } = stmt {
                self.body(&format!("{path}.body"), body)?;
            }
        }
        Ok(())
    }
}

fn read_only(stmt: &ActionStmt) -> bool {
    match stmt {
        ActionStmt::Guard { .. } | ActionStmt::Require { .. } | ActionStmt::Let { .. } => true,
        ActionStmt::Match { arms, .. } => arms.iter().flatten().all(read_only),
        _ => false,
    }
}

pub(super) fn validate(packs: &Packages) -> Check<FilterUsage> {
    let mut filters = FilterUsage::default();
    for &doc in &packs.order {
        let mut validator = Validator {
            doc,
            packs,
            filters: &mut filters,
        };
        for (name, spec) in &doc.actions {
            let path = format!("actions.{name}");
            validator.body(&format!("{path}.body"), &spec.body)?;
            if spec.required_perm == ActionPerm::Read && !spec.body.iter().all(read_only) {
                return Err(at(
                    invalid("read permission cannot authorize effects"),
                    doc,
                    &format!("{path}.required_perm"),
                ));
            }
        }
        for (i, spec) in doc.reactions.iter().enumerate() {
            validator.body(&format!("reactions.{i}.body"), &spec.body)?;
        }
        for (kind, specs) in [("queries", &doc.queries), ("views", &doc.views)] {
            for (name, spec) in specs {
                for (i, stmt) in spec.body.iter().enumerate() {
                    use QueryStmt::*;
                    let path = format!("{kind}.{name}.body.{i}");
                    match stmt {
                        IndexRange { limit, .. }
                        | TextSearch { limit, .. }
                        | SemanticSearch { limit, .. } => {
                            bound(*limit, BudgetLimit::default().max_nodes)
                                .map_err(|e| at(e, doc, &format!("{path}.limit")))?
                        }
                        GraphOp { graph: g, .. } => validator.graph(&format!("{path}.graph"), g)?,
                        _ => {}
                    }
                }
            }
        }
    }
    Ok(filters)
}
