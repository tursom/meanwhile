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
            | ActionStmt::ForEach { body: inner, .. } = stmt
            {
                body(inner, depth + 1)?;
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

fn graph(doc: &BlueprintDoc, path: &str, g: &GraphAst) -> Check<()> {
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
    plan: &'a CompiledPackSet,
}

impl Validator<'_> {
    fn body(&self, base: &str, body: &[ActionStmt]) -> Check<()> {
        use ActionStmt::*;
        let doc = self.doc;
        let hard = BudgetLimit::default();
        for (i, stmt) in body.iter().enumerate() {
            let path = format!("{base}.body.{i}");
            let locate = |err| at(err, doc, &path);
            match stmt {
                StepLoop { max_steps, .. } => {
                    let steps = max_steps.ok_or_else(|| locate(invalid("missing max_steps")))?;
                    bound(steps, hard.max_steps)
                        .map_err(|e| at(e, doc, &format!("{path}.max_steps")))?;
                }
                ForEach {
                    graph: g, limit, ..
                } => {
                    bound(*limit, hard.max_nodes)
                        .map_err(|e| at(e, doc, &format!("{path}.limit")))?;
                    graph(doc, &format!("{path}.graph"), g)?;
                }
                _ => {}
            }
            if let Patch { component, .. }
            | SetField { component, .. }
            | Transfer { component, .. }
            | StepLoop { component, .. } = stmt
            {
                let full = self.packs.component(doc, component).map_err(locate)?;
                if self.plan.comp_schemas[&self.plan.comp_by_name[&full]].ephemeral {
                    return Err(locate(error(
                        ErrorCode::EphemeralWriteForbidden,
                        format!("write to ephemeral component {full}"),
                    )));
                }
            }
            if let StepLoop { body, .. } | ForEach { body, .. } = stmt {
                self.body(&path, body)?;
            }
        }
        Ok(())
    }
}

pub(super) fn validate(packs: &Packages, plan: &CompiledPackSet) -> Check<()> {
    for &doc in &packs.order {
        let validator = Validator { doc, packs, plan };
        for (name, spec) in &doc.actions {
            let path = format!("actions.{name}");
            validator.body(&path, &spec.body)?;
            if spec.required_perm == ActionPerm::Read
                && spec
                    .body
                    .iter()
                    .any(|s| !matches!(s, ActionStmt::Guard { .. }))
            {
                return Err(at(
                    invalid("read permission cannot authorize effects"),
                    doc,
                    &format!("{path}.required_perm"),
                ));
            }
        }
        for (i, spec) in doc.reactions.iter().enumerate() {
            validator.body(&format!("reactions.{i}"), &spec.body)?;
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
                        GraphOp { graph: g, .. } => graph(doc, &format!("{path}.graph"), g)?,
                        _ => {}
                    }
                }
            }
        }
    }
    Ok(())
}
