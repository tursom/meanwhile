//! A continuation owns the request and the intermediate rows. No reader,
//! snapshot, or reference into a compiled plan survives suspension.
use crate::eval::{args, eval};
use crate::view::{view, view_version, View, WorkingSetOverlay};
use crate::{
    bad_reply, EphemeralBatch, OverlayRequest, Pending, QueryOutcome, QueryRequest, ResumePayload,
    RuntimeEngine, SearchChunk, SearchRequest,
};
use meanwhile_blueprint::{CompiledPackSet, ExprPlanId, GraphSpecId, QueryPlan, QueryStmt};
use meanwhile_compute::ReadTracker;
use meanwhile_index::{Bound, IndexEngine};
use meanwhile_model::{
    BudgetKind, BudgetMeter, EntityRef, ErrorCode, KernelError, Revision, ScopeId, Value,
};
use meanwhile_store::Snapshot;
use std::collections::{BTreeMap, BTreeSet};

mod overlay;
mod search;
#[cfg(test)]
mod tests;

type Row = (EntityRef, Option<Value>);
type Statement = QueryStmt<ExprPlanId, GraphSpecId>;

fn invalid(message: &str) -> KernelError {
    KernelError::new(ErrorCode::SchemaInvalid, message)
}

pub(super) enum Reply {
    Search(SearchChunk),
    Overlays(Vec<EphemeralBatch>, bool, BudgetMeter),
}

pub(crate) struct QueryEngine {
    req: QueryRequest,
    cursor: Cursor,
    wait: Wait,
}

struct Cursor {
    pc: usize,
    budget: BudgetMeter,
    // None supplies one parameter-only evaluation. Some([]) supplies zero.
    rows: Option<Vec<Row>>,
    projected: Option<Vec<Value>>,
    text: Option<SearchRequest>,
    preloaded: usize,
    resolved: BTreeSet<(ScopeId, String)>,
    complete: bool,
    degraded: Option<String>,
}

enum Wait {
    Search(SearchRequest),
    Overlay {
        requests: Vec<OverlayRequest>,
        replay: Option<(GraphSpecId, Vec<Row>)>,
    },
}

enum Next {
    Continue,
    Search(SearchRequest, SearchChunk),
    Traverse(GraphSpecId, Vec<Row>),
}

struct Context<'a> {
    engine: &'a RuntimeEngine,
    packs: &'a CompiledPackSet,
    view: &'a View<'a>,
    params: &'a [Value],
    overlays: &'a [EphemeralBatch],
    revision: Revision,
}

impl Context<'_> {
    fn value(
        &self,
        budget: &mut BudgetMeter,
        id: ExprPlanId,
        row: Option<&Row>,
    ) -> Result<Value, KernelError> {
        eval(
            self.packs,
            self.view,
            budget,
            id,
            self.params,
            &[],
            row.map(|r| &r.0),
            row.and_then(|r| r.1.as_ref()),
        )
    }
}

impl QueryEngine {
    pub(crate) fn execute(
        engine: &RuntimeEngine,
        snapshot: Box<dyn Snapshot>,
        packs: &CompiledPackSet,
        mut req: QueryRequest,
    ) -> Result<QueryOutcome, KernelError> {
        // An inaccessible batch must not reserve its ID in a future reply.
        req.overlays.retain(|batch| {
            req.token
                .scope_grants
                .get(&batch.authority_scope)
                .is_some_and(|grant| grant.perms.contains(&meanwhile_model::ActionPerm::Read))
        });
        let cursor = Cursor {
            pc: 0,
            budget: BudgetMeter::new(req.budget),
            rows: None,
            projected: None,
            text: None,
            preloaded: req.overlays.len(),
            resolved: BTreeSet::new(),
            complete: true,
            degraded: None,
        };
        cursor.run(engine, snapshot.as_ref(), packs, req, Next::Continue)
    }

    pub(super) fn prepare_reply(
        &self,
        snapshot: &dyn Snapshot,
        packs: &CompiledPackSet,
        payload: ResumePayload,
    ) -> Result<Reply, KernelError> {
        match (&self.wait, payload) {
            (Wait::Search(request), ResumePayload::Search { chunks }) => {
                let [chunk] = chunks.try_into().map_err(|_| bad_reply())?;
                let valid = match &chunk {
                    SearchChunk::Loaded {
                        search_index,
                        indexed_rev,
                        ..
                    } => {
                        search_index == &request.search_index
                            && *indexed_rev <= request.snapshot_rev
                    }
                    SearchChunk::Unavailable { search_index, .. } => {
                        search_index == &request.search_index
                    }
                };
                valid.then_some(Reply::Search(chunk)).ok_or_else(bad_reply)
            }
            (Wait::Overlay { requests, .. }, ResumePayload::Overlays { chunks }) => {
                let (loaded, complete) =
                    Cursor::accept_overlays(packs, requests, chunks, &self.req.overlays)?;
                let mut budget = self.cursor.budget.clone();
                // Only the new slice is charged. A failed mount must not change the cursor.
                view(
                    snapshot,
                    packs,
                    &self.req.token,
                    &WorkingSetOverlay::default(),
                    &loaded,
                )
                .map_err(|_| bad_reply())?
                .charge_overlays(&mut budget)?;
                Ok(Reply::Overlays(loaded, complete, budget))
            }
            _ => Err(bad_reply()),
        }
    }

    pub(super) fn resume_query(
        self,
        engine: &RuntimeEngine,
        snapshot: Box<dyn Snapshot>,
        packs: &CompiledPackSet,
        reply: Reply,
    ) -> Result<QueryOutcome, KernelError> {
        let Self {
            mut req,
            mut cursor,
            wait,
        } = self;
        let next = match (wait, reply) {
            (Wait::Search(request), Reply::Search(chunk)) => Next::Search(request, chunk),
            (Wait::Overlay { requests, replay }, Reply::Overlays(loaded, complete, budget)) => {
                cursor.budget = budget;
                cursor.complete &= complete;
                cursor.resolved.extend(
                    requests
                        .into_iter()
                        .map(|r| (r.authority_scope, r.evidence_ref)),
                );
                if loaded.is_empty() {
                    Next::Continue
                } else {
                    req.overlays.extend(loaded);
                    match replay {
                        Some((graph, seeds)) => Next::Traverse(graph, seeds),
                        None => Next::Continue,
                    }
                }
            }
            _ => return Err(bad_reply()),
        };
        cursor.run(engine, snapshot.as_ref(), packs, req, next)
    }

    fn suspend(
        self,
        engine: &RuntimeEngine,
        snapshot: &dyn Snapshot,
        packs: &CompiledPackSet,
    ) -> Result<QueryOutcome, KernelError> {
        let branch = self.req.branch.clone();
        let token = self.req.token.clone();
        let suspend = |state| {
            engine.suspend(
                &branch,
                &token,
                snapshot,
                packs,
                Pending::Query(Box::new(state)),
            )
        };
        match &self.wait {
            Wait::Search(request) => Ok(QueryOutcome::NeedsSearch {
                requests: vec![request.clone()],
                continuation: suspend(self)?,
            }),
            Wait::Overlay { requests, .. } => Ok(QueryOutcome::NeedsOverlay {
                requests: requests.clone(),
                continuation: suspend(self)?,
            }),
        }
    }
}

impl Cursor {
    fn run(
        mut self,
        engine: &RuntimeEngine,
        snapshot: &dyn Snapshot,
        packs: &CompiledPackSet,
        req: QueryRequest,
        next: Next,
    ) -> Result<QueryOutcome, KernelError> {
        let plan = packs
            .queries
            .get(&req.query)
            .or_else(|| packs.views.get(&req.query))
            .ok_or_else(|| KernelError::new(ErrorCode::NotFound, "query not found"))?;
        let working = WorkingSetOverlay::default();
        let reader = view(snapshot, packs, &req.token, &working, &req.overlays)?;
        if self.pc == 0 {
            reader.charge_overlays(&mut self.budget)?;
        }
        let params = args(&plan.params, &req.params, &reader)?;
        let cx = Context {
            engine,
            packs,
            view: &reader,
            params: &params,
            overlays: &req.overlays[..self.preloaded],
            revision: snapshot.revision(),
        };
        if let Some(wait) = self.advance(&cx, plan, next)? {
            return QueryEngine {
                req,
                cursor: self,
                wait,
            }
            .suspend(engine, snapshot, packs);
        }
        let data = self.output();
        Ok(QueryOutcome::Done {
            revision: snapshot.revision(),
            view_version: view_version(snapshot, &req.token)?,
            data: Value::List(data),
            complete: self.complete,
            degraded: self.degraded,
        })
    }

    fn output(&mut self) -> Vec<Value> {
        // Project paid for the final maps as it produced them. Otherwise bill
        // the public rows here, in addition to any intermediate compute hits.
        if let Some(projected) = self.projected.take() {
            return projected;
        }
        let mut data = Vec::new();
        for (entity, score) in self.rows.take().unwrap_or_default() {
            let row = match score {
                None => Value::Ref(entity),
                Some(score) => Value::Map(BTreeMap::from([
                    ("entity".into(), Value::Ref(entity)),
                    ("score".into(), score),
                ])),
            };
            if self
                .budget
                .charge(BudgetKind::Bytes, row.canonical_bytes().len() as u64)
                .is_err()
            {
                self.complete = false;
                break;
            }
            data.push(row);
        }
        data
    }

    fn advance(
        &mut self,
        cx: &Context<'_>,
        plan: &QueryPlan,
        next: Next,
    ) -> Result<Option<Wait>, KernelError> {
        match next {
            Next::Continue => {}
            Next::Search(request, chunk) => self.accept_search(cx, request, chunk)?,
            Next::Traverse(graph, seeds) => {
                if let Some(wait) = self.graph(cx, graph, seeds)? {
                    return Ok(Some(wait));
                }
            }
        }
        while let Some(stmt) = plan.body.get(self.pc) {
            self.pc += 1;
            if !matches!(stmt, QueryStmt::SemanticSearch { .. }) {
                self.text = None;
            }
            if let Some(wait) = self.step(cx, stmt)? {
                return Ok(Some(wait));
            }
        }
        Ok(None)
    }

    fn replace(&mut self, rows: Vec<Row>) {
        self.projected = None;
        self.rows = Some(rows);
    }

    fn step(&mut self, cx: &Context<'_>, stmt: &Statement) -> Result<Option<Wait>, KernelError> {
        use QueryStmt::*;
        match stmt {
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
                let mut scalar = |id| cx.value(&mut self.budget, id, None);
                let prefix = prefix
                    .iter()
                    .copied()
                    .map(&mut scalar)
                    .collect::<Result<Vec<_>, _>>()?;
                let lo = gt
                    .map(&mut scalar)
                    .transpose()?
                    .map_or(Bound::Unbounded, Bound::Excluded);
                let hi = lte
                    .map(scalar)
                    .transpose()?
                    .map_or(Bound::Unbounded, Bound::Included);
                let scopes = cx.view.scopes();
                let hits = if let IndexRange { limit, .. } = stmt {
                    let page = IndexEngine::index_range(
                        cx.view,
                        &scopes,
                        index,
                        &prefix,
                        lo,
                        hi,
                        *limit,
                        &mut self.budget,
                    )?;
                    self.complete &= page.complete;
                    page.hits
                } else {
                    IndexEngine::index_min(
                        cx.view,
                        &scopes,
                        index,
                        &prefix,
                        lo,
                        hi,
                        &mut self.budget,
                    )?
                    .into_iter()
                    .collect()
                };
                self.replace(hits.into_iter().map(|hit| (hit.entity, None)).collect());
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
                let Value::Str(query_text) = cx.value(&mut self.budget, *query, None)? else {
                    return Err(invalid("expected search text"));
                };
                let request = SearchRequest {
                    search_index: index.clone(),
                    query_text,
                    authorized_scopes: cx.view.search_scopes(index),
                    snapshot_rev: cx.revision,
                    limit: *limit,
                };
                if matches!(stmt, SemanticSearch { .. }) {
                    if self.text.is_none() {
                        self.replace(vec![]);
                    }
                    if !request.authorized_scopes.is_empty() {
                        return Ok(Some(Wait::Search(request)));
                    }
                    self.text = None;
                } else {
                    let hits = self.lexical(cx, &request)?;
                    self.replace(
                        hits.into_iter()
                            .map(|hit| (hit.entity, Some(Value::Int(hit.score_micros))))
                            .collect(),
                    );
                    self.text = Some(request);
                }
            }
            GraphOp { seed, graph } => {
                let seeds = match seed {
                    None => self.rows.take().unwrap_or_default(),
                    Some(id) => match cx.value(&mut self.budget, *id, None)? {
                        Value::Ref(entity) if cx.view.visible(&entity)? => vec![(entity, None)],
                        Value::Ref(_) | Value::Null => vec![],
                        _ => return Err(invalid("expected graph seed reference")),
                    },
                };
                return self.graph(cx, *graph, seeds);
            }
            ExpandOverlay {
                evidence_ref,
                required_comps,
            } => return self.expand(cx, *evidence_ref, required_comps),
            Project {
                filter_expr,
                fields,
            } => self.project(cx, *filter_expr, fields)?,
        }
        Ok(None)
    }

    fn graph(
        &mut self,
        cx: &Context<'_>,
        graph: GraphSpecId,
        seeds: Vec<Row>,
    ) -> Result<Option<Wait>, KernelError> {
        let spec = cx
            .packs
            .graph_specs
            .get(graph as usize)
            .ok_or_else(|| invalid("unknown graph plan"))?;
        let result = cx.engine.operators.execute(
            spec,
            &seeds,
            cx.view,
            cx.packs,
            &mut ReadTracker::default(),
            &mut self.budget,
        )?;
        self.replace(
            result
                .items
                .into_iter()
                .map(|hit| (hit.entity, hit.score))
                .collect(),
        );
        if result.pending_overlay_refs.is_empty() {
            self.complete &= result.complete;
        } else {
            // Compute reports incomplete even if all discovered locators are
            // already mounted. Only truncation and unresolved replies persist.
            self.complete &= result.truncated_by.is_none();
            let requests = self.traversal_requests(cx, spec, result.pending_overlay_refs)?;
            if !requests.is_empty() {
                return Ok(Some(Wait::Overlay {
                    requests,
                    replay: Some((graph, seeds)),
                }));
            }
        }
        Ok(None)
    }

    fn project(
        &mut self,
        cx: &Context<'_>,
        filter: Option<ExprPlanId>,
        fields: &BTreeMap<String, ExprPlanId>,
    ) -> Result<(), KernelError> {
        let mut output = Vec::new();
        let mut kept = Vec::new();
        let rows = self.rows.take();
        let implicit = rows.is_none();
        for row in rows
            .into_iter()
            .flatten()
            .map(Some)
            .chain(implicit.then_some(None))
        {
            let mut value = |id| cx.value(&mut self.budget, id, row.as_ref());
            if let Some(id) = filter {
                match value(id)? {
                    Value::Bool(true) => {}
                    Value::Bool(false) => continue,
                    _ => return Err(invalid("expected boolean projection filter")),
                }
            }
            let fields = fields
                .iter()
                .map(|(key, &id)| Ok((key.clone(), value(id)?)))
                .collect::<Result<_, KernelError>>()?;
            let item = Value::Map(fields);
            if self
                .budget
                .charge(BudgetKind::Bytes, item.canonical_bytes().len() as u64)
                .is_err()
            {
                self.complete = false;
                break;
            }
            output.push(item);
            kept.extend(row);
        }
        if !implicit || output.is_empty() {
            self.rows = Some(kept);
        }
        self.projected = Some(output);
        Ok(())
    }
}
