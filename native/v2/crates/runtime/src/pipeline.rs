use super::*;
use crate::{
    eval::{args, eval},
    view::{view, view_version, Created, View, WorkingSetOverlay},
};
use meanwhile_blueprint::{ActionStmt, BarrierKind, EdgeFilter, ExprPlanId, GraphSpecId};
use meanwhile_compute::{GraphView, ReadTracker};
use meanwhile_index::{Bound, IndexEngine};
use meanwhile_store::{DeliveryRecord, OutboxEntry, PatchOp, Receipt, ScopedChangeSet};
mod changes;
mod delivery;
pub(crate) mod migration;
mod steps;
mod structure;
pub(crate) use self::changes::search_document;
pub(crate) use self::structure::retired_key;
use steps::Step;

type Stmt = ActionStmt<ExprPlanId, CompTypeId, GraphSpecId>;
type Fields = BTreeMap<String, Value>;
type ResultOf<T> = Result<T, KernelError>;
fn denied() -> KernelError {
    KernelError::new(ErrorCode::Unauthorized, "permission denied")
}
fn bad() -> KernelError {
    KernelError::new(ErrorCode::SchemaInvalid, "invalid action operand")
}
fn exhausted() -> KernelError {
    KernelError::new(ErrorCode::BudgetExceeded, "incomplete action")
}
fn entity(v: Value) -> ResultOf<EntityRef> {
    if let Value::Ref(e) = v {
        Ok(e)
    } else {
        Err(bad())
    }
}
fn integer(v: Value) -> ResultOf<i64> {
    if let Value::Int(n) = v {
        Ok(n)
    } else {
        Err(bad())
    }
}
fn persistent(e: &EntityRef) -> ResultOf<(&ScopeId, &EntityId)> {
    match e {
        EntityRef::Persistent { scope, id } => Ok((scope, id)),
        _ => Err(KernelError::new(
            ErrorCode::EphemeralWriteForbidden,
            "read-only entity",
        )),
    }
}
fn no_overlay(v: &Value) -> ResultOf<()> {
    match v {
        Value::Ref(e) => {
            persistent(e)?;
        }
        Value::List(items) => {
            for x in items {
                no_overlay(x)?
            }
        }
        Value::Map(m) => {
            for x in m.values() {
                no_overlay(x)?
            }
        }
        _ => {}
    }
    Ok(())
}
#[derive(Clone)]
struct Bindings {
    scope: ScopeId,
    params: Vec<Value>,
    event: Vec<Value>,
    node: Option<EntityRef>,
    seq: Seq,
}
enum Work {
    Command(usize),
    Run(Bindings, Vec<Stmt>),
    Edges(Bindings, std::vec::IntoIter<EntityRef>, Vec<Stmt>),
    Step(Bindings, Step),
}
struct Execution<'a> {
    engine: &'a RuntimeEngine,
    packs: &'a CompiledPackSet,
    snapshot: &'a dyn Snapshot,
}
pub(super) struct TransactionPipeline {
    req: ApplyRequest,
    digest: Hash32,
    // Transaction-local, including reactions, repeated loop bodies and resume.
    draw_index: i64,
    budget: BudgetMeter,
    stack: Vec<Work>,
    working: WorkingSetOverlay,
    claims: Vec<Claim>,
    seq: Seq,
    replies: Fields,
    waiting: Option<String>,
    deliveries: Vec<DeliveryRecord>,
    changes: ScopedChangeSet,
}
impl TransactionPipeline {
    pub(super) fn apply(
        engine: &RuntimeEngine,
        store: &dyn WorldStore,
        packs: &CompiledPackSet,
        req: ApplyRequest,
    ) -> ResultOf<ApplyOutcome> {
        if req.batch.request_id.is_empty() || req.batch.commands.is_empty() {
            return Err(bad());
        }
        if !matches!(
            req.token.purpose,
            Purpose::UserWrite | Purpose::BackgroundSync | Purpose::AgentAssist
        ) {
            return Err(denied());
        }
        // Check every command before even considering a receipt, including later commands.
        for call in &req.batch.commands {
            let plan = packs.actions.get(&call.action).ok_or_else(missing)?;
            let g = req.token.scope_grants.get(&call.scope).ok_or_else(denied)?;
            if ![ActionPerm::Read, ActionPerm::Write, plan.required_perm]
                .iter()
                .all(|p| g.perms.contains(p))
            {
                return Err(denied());
            }
        }
        let digest = changes::request_digest(&req, packs.pack_digest);
        if !req.batch.preview {
            if let Some(receipt) = store.get_receipt(&req.batch.request_id)? {
                return changes::replay(store, packs, &req, digest, receipt);
            }
        }
        let snapshot = store.open_snapshot(&req.branch, None)?;
        check_lock(snapshot.as_ref(), packs)?;
        if snapshot.revision() != req.expected_rev {
            return Err(KernelError::new(
                ErrorCode::VersionConflict,
                "branch advanced",
            ));
        }
        let mut tx = Self {
            budget: BudgetMeter::new(req.batch.budget),
            stack: (0..req.batch.commands.len())
                .rev()
                .map(Work::Command)
                .collect(),
            req,
            digest,
            draw_index: 0,
            working: WorkingSetOverlay::new(),
            claims: vec![],
            seq: Seq(0),
            replies: Fields::new(),
            waiting: None,
            deliveries: vec![],
            changes: ScopedChangeSet {
                patches: vec![],
                outbox: vec![],
            },
        };
        view(
            snapshot.as_ref(),
            packs,
            &tx.req.token,
            &tx.working,
            &tx.req.batch.overlays,
        )?
        .charge_overlays(&mut tx.budget)?;
        tx.run(engine, store, snapshot, packs)
    }
    pub(super) fn prepare_reply(&self, payload: ResumePayload) -> ResultOf<Value> {
        let ResumePayload::BarrierReplies { mut replies } = payload else {
            return Err(bad_reply());
        };
        let task = self.waiting.as_ref().ok_or_else(invalid)?;
        let reply = replies.remove(task).ok_or_else(bad_reply)?;
        if !replies.is_empty() || reply == Value::Null {
            return Err(bad_reply());
        }
        no_overlay(&reply).map_err(|_| bad_reply())?;
        Ok(reply)
    }
    pub(super) fn resume(
        mut self,
        engine: &RuntimeEngine,
        store: &dyn WorldStore,
        snapshot: Box<dyn Snapshot>,
        packs: &CompiledPackSet,
        reply: Value,
    ) -> ResultOf<ApplyOutcome> {
        let task = self.waiting.take().ok_or_else(invalid)?;
        self.budget
            .charge(BudgetKind::Bytes, reply.canonical_bytes().len() as u64)?;
        self.changes.patches.push(PatchOp::PutAudit {
            key: format!("barriers/{task}/reply"),
            value: reply.clone(),
        });
        self.replies.insert(task, reply);
        self.run(engine, store, snapshot, packs)
    }
    fn run(
        mut self,
        engine: &RuntimeEngine,
        store: &dyn WorldStore,
        snapshot: Box<dyn Snapshot>,
        packs: &CompiledPackSet,
    ) -> ResultOf<ApplyOutcome> {
        let cx = Execution {
            engine,
            packs,
            snapshot: snapshot.as_ref(),
        };
        while let Some(work) = self.stack.pop() {
            self.budget.charge(BudgetKind::VmOps, 1)?;
            match work {
                Work::Command(i) => {
                    let call = &self.req.batch.commands[i];
                    let action = &packs.actions[&call.action];
                    let reader = view(
                        cx.snapshot,
                        packs,
                        &self.req.token,
                        &self.working,
                        &self.req.batch.overlays,
                    )?;
                    let params = args(&action.params, &call.args, &reader, &mut self.budget)?;
                    let b = Bindings {
                        scope: call.scope.clone(),
                        params,
                        event: vec![],
                        node: None,
                        seq: self.seq,
                    };
                    for &id in &action.guards {
                        self.guard(&cx, &b, id, None)?;
                    }
                    self.push(&b, &action.body);
                }
                Work::Run(mut b, mut body) => {
                    // Locals live for this body only. Schedule its tail below any
                    // nested blocks and reactions, including across suspension.
                    let depth = self.stack.len();
                    let request = self.statement(&cx, &mut b, body.pop().ok_or_else(bad)?)?;
                    if !body.is_empty() {
                        self.stack.insert(depth, Work::Run(b, body));
                    }
                    if let Some(request) = request {
                        self.waiting = Some(request.task_id.clone());
                        let branch = self.req.branch.clone();
                        let token = self.req.token.clone();
                        let continuation = engine.suspend(
                            &branch,
                            &token,
                            cx.snapshot,
                            packs,
                            Pending::Apply(Box::new(self)),
                        )?;
                        return Ok(ApplyOutcome::Suspended {
                            continuation,
                            barriers: vec![request],
                            overlay_requests: vec![],
                            search_requests: vec![],
                        });
                    }
                }
                Work::Edges(b, mut edges, body) => {
                    // Freeze membership at loop entry, but run each body against
                    // current state. Never duplicate the body for every pending edge.
                    if let Some(edge) = edges.next() {
                        let mut inner = b.clone();
                        inner.params.push(Value::Ref(edge));
                        let statements = body.iter().rev().cloned().collect();
                        if edges.len() != 0 {
                            self.stack.push(Work::Edges(b, edges, body));
                        }
                        self.stack.push(Work::Run(inner, statements));
                    }
                }
                Work::Step(b, step) => self.step(&cx, b, step)?,
            }
        }
        self.finish(store, &cx)
    }
    fn view<'a>(&'a self, cx: &'a Execution<'_>) -> ResultOf<View<'a>> {
        view(
            cx.snapshot,
            cx.packs,
            &self.req.token,
            &self.working,
            &self.req.batch.overlays,
        )
    }
    fn metered_view<'a>(
        &'a mut self,
        cx: &'a Execution<'_>,
    ) -> ResultOf<(View<'a>, &'a mut BudgetMeter)> {
        let graph = view(
            cx.snapshot,
            cx.packs,
            &self.req.token,
            &self.working,
            &self.req.batch.overlays,
        )?;
        Ok((graph, &mut self.budget))
    }
    fn value(&mut self, cx: &Execution<'_>, b: &Bindings, id: ExprPlanId) -> ResultOf<Value> {
        let (graph, meter) = self.metered_view(cx)?;
        eval(
            cx.packs,
            &graph,
            meter,
            id,
            &b.params,
            &b.event,
            b.node.as_ref(),
            None,
        )
    }
    fn fields(
        &mut self,
        cx: &Execution<'_>,
        b: &Bindings,
        m: BTreeMap<String, ExprPlanId>,
    ) -> ResultOf<Fields> {
        m.into_iter()
            .map(|(k, id)| Ok((k, self.value(cx, b, id)?)))
            .collect()
    }
    fn guard(
        &mut self,
        cx: &Execution<'_>,
        b: &Bindings,
        id: ExprPlanId,
        reason: Option<String>,
    ) -> ResultOf<()> {
        if self.value(cx, b, id)? != Value::Bool(true) {
            return Err(KernelError {
                code: ErrorCode::GuardRejected,
                message: reason.unwrap_or_else(|| "guard rejected".into()),
                span: cx.packs.source_map.get(&id).cloned(),
            });
        }
        Ok(())
    }
    fn bind(&mut self, b: &mut Bindings, value: Value) -> ResultOf<()> {
        self.budget
            .charge(BudgetKind::Bytes, value.canonical_bytes().len() as u64)?;
        b.params.push(value);
        Ok(())
    }
    fn push(&mut self, b: &Bindings, body: &[Stmt]) {
        if !body.is_empty() {
            self.stack
                .push(Work::Run(b.clone(), body.iter().rev().cloned().collect()));
        }
    }
    fn statement(
        &mut self,
        cx: &Execution<'_>,
        b: &mut Bindings,
        stmt: Stmt,
    ) -> ResultOf<Option<BarrierRequest>> {
        match stmt {
            Stmt::Guard { expr } => self.guard(cx, b, expr, None)?,
            Stmt::Require { expr, reason } => self.guard(cx, b, expr, Some(reason))?,
            Stmt::Let { value, .. } => {
                let captured = self.value(cx, b, value)?;
                self.bind(b, captured)?;
            }
            Stmt::Match { selector, arms } => {
                let selected = integer(self.value(cx, b, selector)?)?;
                let index = usize::try_from(selected).map_err(|_| bad())?;
                // Only the chosen block goes on the continuation stack, never the selector.
                self.push(b, arms.get(index).ok_or_else(bad)?);
            }
            Stmt::Random { low, high, .. } => {
                let low = integer(self.value(cx, b, low)?)?;
                let high = integer(self.value(cx, b, high)?)?;
                // The receipt digest covers the request ID but not the preview flag.
                let key = Value::Int(self.draw_index);
                let value = meanwhile_vm::draw(&self.digest.0, &key, low, high)?;
                self.draw_index = self.draw_index.checked_add(1).ok_or_else(exhausted)?;
                self.bind(b, Value::Int(value))?;
            }
            Stmt::CreateNode {
                id,
                bind,
                components,
            } => {
                let created = self.create(cx, b, id, Created::Node, components)?;
                if bind.is_some() {
                    b.params.push(Value::Ref(created));
                }
            }
            Stmt::CreateEdge {
                id,
                bind,
                from,
                to,
                components,
            } => {
                let src = self.endpoint(cx, b, from)?;
                let dst = self.endpoint(cx, b, to)?;
                let created = self.create(cx, b, id, Created::Edge { src, dst }, components)?;
                if bind.is_some() {
                    b.params.push(Value::Ref(created));
                }
            }
            Stmt::DeleteNode { target } => self.delete(cx, b, target, false)?,
            Stmt::DeleteEdge { target } => self.delete(cx, b, target, true)?,
            Stmt::Claim { target, path } => {
                let owner = entity(self.value(cx, b, target)?)?;
                if persistent(&owner)?.0 != &b.scope {
                    return Err(denied());
                }
                if self.claims.iter().any(|c| {
                    c.owner == owner && (c.path.starts_with(&path) || path.starts_with(&c.path))
                }) {
                    return Err(KernelError::new(
                        ErrorCode::ClaimConflict,
                        "overlapping paths",
                    ));
                }
                self.claims.push(Claim { owner, path });
            }
            Stmt::SetField {
                target,
                component,
                field,
                value,
            } => {
                let e = entity(self.value(cx, b, target)?)?;
                let v = self.value(cx, b, value)?;
                self.patch(cx, b, &e, component, Fields::from([(field, v)]))?;
            }
            Stmt::Patch {
                target,
                component,
                fields,
            } => {
                let e = entity(self.value(cx, b, target)?)?;
                let values = self.fields(cx, b, fields)?;
                self.patch(cx, b, &e, component, values)?;
            }
            Stmt::Transfer {
                from,
                to,
                component,
                field,
                amount,
            } => {
                let a = entity(self.value(cx, b, from)?)?;
                let z = entity(self.value(cx, b, to)?)?;
                let amount = self.value(cx, b, amount)?;
                self.transfer(cx, b, [a, z], component, field, amount)?;
            }
            Stmt::Emit { occurrence, fields } => {
                // Execute the projection before any later statement mutates the working graph.
                self.seq.0 = self.seq.0.checked_add(1).ok_or_else(exhausted)?;
                let event = self.fields(cx, b, fields)?.into_values().collect();
                let next = Bindings {
                    scope: b.scope.clone(),
                    params: vec![],
                    event,
                    node: None,
                    seq: self.seq,
                };
                if let Some(rules) = cx.packs.reactions_by_occ.get(&occurrence) {
                    for rule in rules.iter().rev() {
                        if let Some(id) = rule.filter_expr {
                            if self.value(cx, &next, id)? != Value::Bool(true) {
                                continue;
                            }
                        }
                        self.push(&next, &rule.body);
                    }
                }
            }
            Stmt::ForEach {
                seed,
                graph,
                limit,
                body,
            } => {
                let root = entity(self.value(cx, b, seed)?)?;
                let v = view(
                    cx.snapshot,
                    cx.packs,
                    &self.req.token,
                    &self.working,
                    &self.req.batch.overlays,
                )?;
                let spec = cx.packs.graph_specs.get(graph as usize).ok_or_else(bad)?;
                let result = cx.engine.operators.execute(
                    spec,
                    &[(root, None)],
                    &v,
                    cx.packs,
                    &mut ReadTracker::default(),
                    &mut self.budget,
                )?;
                if !result.complete || result.items.len() > limit as usize {
                    return Err(exhausted());
                }
                for item in result.items.into_iter().rev() {
                    self.push(
                        &Bindings {
                            node: Some(item.entity),
                            ..b.clone()
                        },
                        &body,
                    )
                }
            }
            Stmt::ForEachEdge {
                seed,
                direction,
                component,
                scan,
                limit,
                body,
                ..
            } => {
                let root = entity(self.value(cx, b, seed)?)?;
                let graph = view(
                    cx.snapshot,
                    cx.packs,
                    &self.req.token,
                    &self.working,
                    &self.req.batch.overlays,
                )?;
                let filter = EdgeFilter {
                    primary_comp: Some(component),
                    ..Default::default()
                };
                self.budget.charge(BudgetKind::Steps, 1)?;
                self.budget.charge(BudgetKind::Nodes, 1)?;
                // No additional predicate: every visible edge counts toward
                // both bounds. A prefix must never reach the loop body.
                let mut remaining = scan.min(limit);
                let edges = graph.try_adjacent(&root, direction, &filter, |summary| {
                    remaining = remaining.checked_sub(1).ok_or_else(exhausted)?;
                    self.budget.charge(BudgetKind::Scans, 1)?;
                    self.budget.charge(BudgetKind::Hops, 1)?;
                    self.budget.charge(BudgetKind::Nodes, 1)?;
                    self.budget.charge(
                        BudgetKind::Bytes,
                        Value::Ref(summary.edge.clone()).canonical_bytes().len() as u64,
                    )
                })?;
                if !body.is_empty() && !edges.is_empty() {
                    let ids: Vec<_> = edges.into_keys().collect();
                    self.stack
                        .push(Work::Edges(b.clone(), ids.into_iter(), body));
                }
            }
            Stmt::StepLoop {
                clock,
                target,
                index,
                component,
                field,
                max_steps,
                hook,
                body,
            } => {
                let clock = entity(self.value(cx, b, clock)?)?;
                let target = integer(self.value(cx, b, target)?)?;
                self.stack.push(Work::Step(
                    b.clone(),
                    Step {
                        clock,
                        target,
                        index,
                        component,
                        field,
                        remaining: max_steps.ok_or_else(bad)?,
                        hook,
                        body,
                    },
                ));
            }
            Stmt::ReduceHooks {
                hook,
                args,
                reducer,
            } => {
                let inputs = self.fields(cx, b, args)?.into_values().collect();
                let out = self.reduce(cx, &hook, inputs, &reducer)?;
                self.replies.insert(hook, out);
            }
            // Every emission already drains its reaction stack before the next step.
            Stmt::YieldBoundary => {}
            Stmt::Deliver { channel, fields } => {
                let values = self.fields(cx, b, fields)?;
                self.deliver(cx, b, channel, None, values)?;
            }
            Stmt::Bridge { bridge, fields } => {
                let values = self.fields(cx, b, fields)?;
                self.deliver(cx, b, String::new(), Some(bridge), values)?;
            }
            Stmt::Barrier {
                kind,
                reason,
                fields,
            } => {
                let input_slice = Value::Map(self.fields(cx, b, fields)?);
                no_overlay(&input_slice)?;
                let task_id = format!(
                    "{}-{}-{}",
                    hex::encode(self.digest.0),
                    b.seq.0,
                    self.changes.patches.len()
                );
                self.changes.patches.push(PatchOp::PutAudit {
                    key: format!("barriers/{task_id}"),
                    value: input_slice.clone(),
                });
                if kind == BarrierKind::MustComplete {
                    return Ok(Some(BarrierRequest {
                        task_id,
                        target_scope: b.scope.clone(),
                        reason,
                        input_slice,
                    }));
                }
                self.replies.insert(task_id, input_slice);
            }
        }
        Ok(None)
    }
}
