//! Read-only guide evaluation. The host pins a snapshot and resolves its locked
//! program; all decisions below use one redacted reader and one running meter.
use crate::graph_inspect::{local_graph, WorldGraphResult};
use crate::query::{EmbeddedQuery, EmbeddedRows};
use crate::view::{self, WorkingSetOverlay};
use crate::{check_lock, eval, missing, RuntimeEngine};
use meanwhile_blueprint::{
    ActionPlan, ActionStmt, CompiledGuide, CompiledPackSet, ExprOp, ExprPlanId, FieldSchema,
    FocusVarSpec, GraphSpecId, PackGuide, Params, SlotRef,
};
use meanwhile_model::*;
use meanwhile_store::Snapshot;
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, BTreeSet};

#[cfg(test)]
mod tests;

type Result<T> = std::result::Result<T, KernelError>;
type Bindings = BTreeMap<String, Value>;
type Labels = BTreeMap<String, String>;

#[derive(Deserialize)]
#[serde(untagged)]
pub enum FocusInput {
    Tagged(Value),
    Text(String),
    Bool(bool),
    Int(i64),
    Float(FiniteF64),
    Null,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct HorizonEvalRequest {
    pub token: AuthorityToken,
    pub default_scope: Option<ScopeId>,
    #[serde(default)]
    pub focus: BTreeMap<String, FocusInput>,
    #[serde(default)]
    pub lens: String,
    #[serde(default)]
    pub include_graph: bool,
    #[serde(default)]
    pub budget: BudgetLimit,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct AffordanceEvalRequest {
    pub token: AuthorityToken,
    pub default_scope: Option<ScopeId>,
    #[serde(default)]
    pub focus: BTreeMap<String, FocusInput>,
    pub op: String,
    #[serde(default)]
    pub budget: BudgetLimit,
}

#[derive(Default, Serialize)]
struct Identity {
    title: Option<String>,
    role: Option<String>,
    rules: Vec<String>,
}

#[derive(Serialize)]
struct Unresolved {
    name: String,
    #[serde(rename = "type")]
    ty: String,
    candidates: Vec<Value>,
}

#[derive(Default, Serialize)]
struct Focus {
    bindings: Bindings,
    unresolved: Vec<Unresolved>,
}

#[derive(Clone, Serialize)]
struct Lens {
    id: String,
    label: Option<String>,
    summary: Option<String>,
}

#[derive(Serialize)]
struct HorizonView {
    op: String,
    alias: Option<String>,
    label: Option<String>,
    summary: Option<String>,
    complete: bool,
    degraded: Option<String>,
    empty: bool,
    fields: Labels,
    data: Value,
}

#[derive(Serialize)]
struct SkippedView {
    op: String,
    missing_focus: Vec<String>,
}

#[derive(Serialize)]
struct ActionInfo {
    op: String,
    alias: Option<String>,
    label: Option<String>,
    summary: Option<String>,
    required_perm: ActionPerm,
    perm_ready: bool,
    confirm_required: bool,
}

#[derive(Serialize)]
struct Affordance {
    #[serde(flatten)]
    info: ActionInfo,
    bound_args: Vec<String>,
    missing_params: Vec<String>,
}

#[derive(Serialize)]
pub struct HorizonEvalResult {
    identity: Identity,
    focus: Focus,
    lens: Lens,
    notes: Vec<String>,
    views: Vec<HorizonView>,
    skipped_views: Vec<SkippedView>,
    graph: Option<WorldGraphResult>,
    lenses: Vec<Lens>,
    affordances: Vec<Affordance>,
}

#[derive(Serialize)]
struct Parameter {
    name: String,
    #[serde(rename = "type")]
    ty: String,
    required: bool,
    description: Option<String>,
    bound_value: Option<Value>,
    enum_values: Vec<String>,
    min: Option<i64>,
    max: Option<i64>,
}

#[derive(Serialize)]
pub struct AffordanceEvalResult {
    available: bool,
    blocked_reason: Option<String>,
    #[serde(flatten)]
    info: Option<ActionInfo>,
    scope: Option<ScopeId>,
    params: Vec<Parameter>,
}

fn invalid() -> KernelError {
    KernelError::new(ErrorCode::SchemaInvalid, "invalid focus")
}

fn optional(ty: &str) -> Option<&str> {
    ty.strip_prefix("optional(")?.strip_suffix(')')
}

fn focus_value(
    spec: &FocusVarSpec,
    input: Option<FocusInput>,
    scope: Option<&ScopeId>,
) -> Result<Option<Value>> {
    let ty = optional(&spec.ty).unwrap_or(&spec.ty);
    let text = |s: String| -> Result<Value> {
        if !matches!(ty, "ref" | "ref(any)" | "ref(node)" | "ref(edge)") {
            return Ok(Value::Str(s));
        }
        let (scope, id) = match s.split_once(':') {
            Some((scope, id)) => (ScopeId(scope.into()), id),
            None => (scope.cloned().ok_or_else(invalid)?, s.as_str()),
        };
        if scope.0.is_empty() || id.is_empty() {
            return Err(invalid());
        }
        let id = if ty == "ref(edge)" {
            EntityId::Edge(EdgeId(id.into()))
        } else {
            EntityId::Node(NodeId(id.into()))
        };
        Ok(Value::Ref(EntityRef::Persistent { scope, id }))
    };
    Ok(Some(match input {
        Some(FocusInput::Tagged(value)) => value,
        Some(FocusInput::Text(s)) => text(s)?,
        Some(FocusInput::Bool(b)) => Value::Bool(b),
        Some(FocusInput::Int(i)) => Value::Int(i),
        Some(FocusInput::Float(f)) => Value::Float(f),
        Some(FocusInput::Null) => Value::Null,
        None if ty.starts_with("ref(") || ty == "ref" => {
            let Some(id) = spec.default.as_ref().and_then(|v| v.as_str()) else {
                return Ok(None);
            };
            text(id.to_owned())?
        }
        None => {
            return FieldSchema {
                ty: spec.ty.clone(),
                default: spec.default.clone(),
                min: None,
                max: None,
            }
            .default_literal()
        }
    }))
}

struct Frame<'a> {
    query: EmbeddedQuery<'a>,
    token: &'a AuthorityToken,
    scope: Option<ScopeId>,
    budget: BudgetMeter,
    focus: Focus,
    slots: Vec<Value>,
    unresolved: BTreeSet<usize>,
}

impl<'a> Frame<'a> {
    fn new(
        query: EmbeddedQuery<'a>,
        token: &'a AuthorityToken,
        scope: Option<ScopeId>,
        mut input: BTreeMap<String, FocusInput>,
        limit: BudgetLimit,
        guide: &CompiledGuide,
        roots: &[String],
    ) -> Result<Self> {
        let scopes = query.view.scopes();
        if scopes.is_empty() || scope.as_ref().is_some_and(|s| !scopes.contains(s)) {
            return Err(KernelError::new(
                ErrorCode::Unauthorized,
                "read permission required",
            ));
        }
        let scope = scope.or_else(|| (scopes.len() == 1).then(|| scopes[0].clone()));
        let mut frame = Self {
            query,
            token,
            scope,
            budget: BudgetMeter::new(limit),
            focus: Focus::default(),
            slots: vec![],
            unresolved: BTreeSet::new(),
        };
        if input.keys().any(|name| !guide.focus.contains_key(name)) {
            return Err(invalid());
        }
        let roots: BTreeSet<_> = roots.iter().collect();
        let root_guides: Vec<_> = frame
            .query
            .packs
            .pack_order
            .iter()
            .rev()
            .filter(|(id, _)| roots.contains(id))
            .filter_map(|(id, _)| guide.packs.get(id))
            .collect();
        for name in &guide.focus_order {
            // The compiled table already accounts for dependency overrides.
            // Prefer explicit root defaults even for unrelated installed packs.
            let spec = root_guides
                .iter()
                .filter_map(|g| g.focus.get(name))
                .find(|f| f.default.is_some())
                .unwrap_or(&guide.focus[name]);
            let mut value = focus_value(spec, input.remove(name), frame.scope.as_ref())?;
            if let Some(v) = &value {
                if let Err(e) = frame.query.view.validate(v, &spec.ty) {
                    if e.code != ErrorCode::NotFound {
                        return Err(e);
                    }
                    // A missing entity and an unreadable one are indistinguishable.
                    value = None;
                }
            }
            if value.is_none() && optional(&spec.ty).is_none() {
                frame.unresolved.insert(frame.slots.len());
                frame.focus.unresolved.push(Unresolved {
                    name: name.clone(),
                    ty: spec.ty.clone(),
                    candidates: vec![],
                });
                frame.slots.push(Value::Null);
            } else {
                let value = value.unwrap_or(Value::Null);
                frame
                    .budget
                    .charge(BudgetKind::Bytes, value.canonical_bytes().len() as u64)?;
                frame.focus.bindings.insert(name.clone(), value.clone());
                frame.slots.push(value);
            }
        }
        Ok(frame)
    }

    fn when(&mut self, condition: Option<ExprPlanId>) -> Result<bool> {
        let Some(id) = condition else { return Ok(true) };
        if uses_missing(self.query.packs, id, &self.unresolved) {
            return Ok(false);
        }
        test(&self.query, &mut self.budget, id, &self.slots)
    }

    fn bind(&self, params: &Params, bind: &Labels) -> (Bindings, Vec<String>) {
        let mut bound = Bindings::new();
        let mut missing = vec![];
        for (name, ty) in params {
            let value = bind.get(name).and_then(|f| self.focus.bindings.get(f));
            if let Some(v) = value.filter(|v| **v != Value::Null || optional(ty).is_some()) {
                bound.insert(name.clone(), v.clone());
            } else if optional(ty).is_none() {
                missing.push(name.clone());
            }
        }
        (bound, missing)
    }

    fn read(
        &mut self,
        op: &str,
        skipped: &mut Vec<SkippedView>,
        limit: usize,
    ) -> Result<Option<HorizonView>> {
        let packs = self.query.packs;
        let plan = packs
            .queries
            .get(op)
            .or_else(|| packs.views.get(op))
            .ok_or_else(missing)?;
        let empty = Default::default();
        let g = plan.guide.as_ref().unwrap_or(&empty);
        // Check before binding: even the skipped list must not reveal a locked view.
        if !self.when(g.when)? {
            return Ok(None);
        }
        let (mut values, missing) = self.bind(&plan.params, &g.bind);
        if !missing.is_empty() {
            let names: BTreeSet<_> = missing
                .into_iter()
                .map(|p| g.bind.get(&p).cloned().unwrap_or(p))
                .collect();
            skipped.push(SkippedView {
                op: op.into(),
                missing_focus: names.into_iter().collect(),
            });
            return Ok(None);
        }
        for name in plan.params.keys() {
            values.entry(name.clone()).or_insert(Value::Null);
        }
        let result = match self.query.run(plan, &values, &mut self.budget, limit) {
            Ok(result) => result,
            Err(e) if matches!(e.code, ErrorCode::NotFound | ErrorCode::Unauthorized) => {
                EmbeddedRows {
                    rows: vec![],
                    complete: false,
                    degraded: Some("unavailable".into()),
                }
            }
            Err(e) => return Err(e),
        };
        Ok(Some(HorizonView {
            op: op.into(),
            alias: g.alias.clone(),
            label: g.label.clone(),
            summary: g.summary.clone(),
            complete: result.complete,
            degraded: result.degraded,
            empty: g.hide_empty && result.rows.is_empty(),
            fields: g.fields.clone(),
            data: Value::List(result.rows),
        }))
    }

    fn candidates(&mut self, guide: &CompiledGuide) -> Result<()> {
        for i in 0..self.focus.unresolved.len() {
            let key = &self.focus.unresolved[i].name;
            if let Some(op) = &guide.focus[key].from_query {
                if let Some(HorizonView {
                    data: Value::List(rows),
                    ..
                }) = self.read(op, &mut vec![], 20)?
                {
                    self.focus.unresolved[i].candidates = rows;
                }
            }
        }
        Ok(())
    }

    fn unlocked(&mut self, plan: &ActionPlan, bound: &Bindings) -> Result<bool> {
        if let Some(id) = plan.guide.as_ref().and_then(|g| g.when) {
            return self.when(Some(id));
        }
        // Guard slots belong to the action, not the guide. Never evaluate a
        // guard against a guessed value for a parameter still to be supplied.
        let mut missing = BTreeSet::new();
        let mut values = vec![];
        for name in plan.params.keys() {
            if !bound.contains_key(name) {
                missing.insert(values.len());
            }
            values.push(bound.get(name).cloned().unwrap_or(Value::Null));
        }
        for &id in &plan.guards {
            if !uses_missing(self.query.packs, id, &missing)
                && !test(&self.query, &mut self.budget, id, &values)?
            {
                return Ok(false);
            }
        }
        Ok(true)
    }

    fn info(&self, op: &str, plan: &ActionPlan) -> ActionInfo {
        let g = plan.guide.as_ref();
        let perm_ready = self
            .scope
            .as_ref()
            .and_then(|s| self.token.scope_grants.get(s))
            .is_some_and(|grant| grant.perms.contains(&plan.required_perm));
        ActionInfo {
            op: op.into(),
            alias: g.and_then(|g| g.alias.clone()),
            label: g.and_then(|g| g.label.clone()),
            summary: g.and_then(|g| g.summary.clone()),
            required_perm: plan.required_perm,
            perm_ready,
            confirm_required: plan.required_perm == ActionPerm::Author
                || g.and_then(|g| g.confirm) == Some(true),
        }
    }
}

fn uses_missing(packs: &CompiledPackSet, id: ExprPlanId, missing: &BTreeSet<usize>) -> bool {
    !missing.is_empty() && packs.expr_plans[id as usize].ops.iter().any(|op| {
        matches!(op, ExprOp::LoadSlot(_, SlotRef::Param(i)) if missing.contains(&usize::from(*i)))
    })
}

fn test(
    query: &EmbeddedQuery<'_>,
    budget: &mut BudgetMeter,
    id: ExprPlanId,
    slots: &[Value],
) -> Result<bool> {
    match eval::eval(query.packs, query.view, budget, id, slots, &[], None, None) {
        Ok(value) => Ok(value == Value::Bool(true)),
        Err(e)
            if matches!(
                e.code,
                ErrorCode::NotFound | ErrorCode::Unauthorized | ErrorCode::SchemaInvalid
            ) =>
        {
            Ok(false)
        }
        Err(e) => Err(e),
    }
}

fn ordered<'a>(
    packs: &'a CompiledPackSet,
    guide: &'a CompiledGuide,
    roots: &[String],
) -> Vec<(bool, &'a PackGuide<ExprPlanId>)> {
    let mut seen = BTreeSet::new();
    roots
        .iter()
        .map(|r| (true, r))
        .chain(packs.pack_order.iter().map(|(id, _)| (false, id)))
        .filter(|(_, id)| seen.insert(*id))
        .filter_map(|(root, id)| Some((root, guide.packs.get(id)?)))
        .collect()
}

impl RuntimeEngine {
    pub fn eval_horizon(
        &self,
        snapshot: &dyn Snapshot,
        packs: &CompiledPackSet,
        roots: &[String],
        req: HorizonEvalRequest,
    ) -> Result<HorizonEvalResult> {
        check_lock(snapshot, packs)?;
        let working = WorkingSetOverlay::new();
        let view = view::view(snapshot, packs, &req.token, &working, &[])?;
        let query = EmbeddedQuery {
            engine: self,
            packs,
            view: &view,
            revision: snapshot.revision(),
        };
        let empty = CompiledGuide::default();
        let guide = packs.guide.as_ref().unwrap_or(&empty);
        let mut frame = Frame::new(
            query,
            &req.token,
            req.default_scope,
            req.focus,
            req.budget,
            guide,
            roots,
        )?;
        frame.candidates(guide)?;
        let mut identity = Identity::default();
        let mut notes = vec![];
        let mut lenses = vec![];
        let mut entry = vec![];
        let mut visible = BTreeMap::new();
        for (root, g) in ordered(packs, guide, roots) {
            if identity.title.is_none() {
                identity.title.clone_from(&g.title);
            }
            if identity.role.is_none() {
                identity.role.clone_from(&g.role);
            }
            identity.rules.extend(g.rules.iter().cloned());
            if root {
                entry.extend(g.entry.iter().cloned());
            }
            for note in &g.notes {
                if frame.when(note.when)? {
                    notes.push(note.text.clone());
                }
            }
            for (key, lens) in &g.lenses {
                if !visible.contains_key(key) && frame.when(lens.when)? {
                    let info = Lens {
                        id: key.clone(),
                        label: lens.label.clone(),
                        summary: lens.summary.clone(),
                    };
                    visible.insert(key, (info.clone(), &lens.views));
                    lenses.push(info);
                }
            }
        }
        let (lens, ops) = if req.lens.is_empty() || req.lens == "entry" {
            (
                Lens {
                    id: "entry".into(),
                    label: None,
                    summary: None,
                },
                &entry,
            )
        } else {
            visible.remove(&req.lens).ok_or_else(missing)?
        };
        let mut views = vec![];
        let mut skipped_views = vec![];
        for op in ops {
            if let Some(view) = frame.read(op, &mut skipped_views, usize::MAX)? {
                views.push(view);
            }
        }
        let graph = if views.is_empty() || req.include_graph {
            let seeds = frame
                .focus
                .bindings
                .values()
                .filter_map(|v| match v {
                    Value::Ref(
                        id @ EntityRef::Persistent {
                            id: EntityId::Node(_),
                            ..
                        },
                    ) => Some(id.clone()),
                    _ => None,
                })
                .collect();
            Some(local_graph(
                snapshot,
                packs,
                &view,
                &req.token,
                seeds,
                &mut frame.budget,
            )?)
        } else {
            None
        };
        let mut affordances = vec![];
        for (op, action) in &packs.actions {
            if action.required_perm == ActionPerm::SystemSync {
                continue;
            }
            let empty = Default::default();
            let g = action.guide.as_ref().unwrap_or(&empty);
            if g.lens.as_ref().is_some_and(|key| key != &lens.id) {
                continue;
            }
            let info = frame.info(op, action);
            if packs.guide.is_none() && !info.perm_ready {
                continue;
            }
            let (bound, missing_params) = frame.bind(&action.params, &g.bind);
            if frame.unlocked(action, &bound)? {
                affordances.push(Affordance {
                    info,
                    bound_args: bound.into_keys().collect(),
                    missing_params,
                });
            }
        }
        Ok(HorizonEvalResult {
            identity,
            focus: frame.focus,
            lens,
            notes,
            views,
            skipped_views,
            graph,
            lenses,
            affordances,
        })
    }

    pub fn eval_affordance(
        &self,
        snapshot: &dyn Snapshot,
        packs: &CompiledPackSet,
        roots: &[String],
        req: AffordanceEvalRequest,
    ) -> Result<AffordanceEvalResult> {
        check_lock(snapshot, packs)?;
        let working = WorkingSetOverlay::new();
        let view = view::view(snapshot, packs, &req.token, &working, &[])?;
        let query = EmbeddedQuery {
            engine: self,
            packs,
            view: &view,
            revision: snapshot.revision(),
        };
        let empty = CompiledGuide::default();
        let guide = packs.guide.as_ref().unwrap_or(&empty);
        let mut frame = Frame::new(
            query,
            &req.token,
            req.default_scope,
            req.focus,
            req.budget,
            guide,
            roots,
        )?;
        let op = guide.action_aliases.get(&req.op).unwrap_or(&req.op);
        let action = packs
            .actions
            .get(op)
            .filter(|a| a.required_perm != ActionPerm::SystemSync)
            .ok_or_else(missing)?;
        let info = frame.info(op, action);
        if packs.guide.is_none() && !info.perm_ready {
            return Err(missing());
        }
        let empty = Default::default();
        let g = action.guide.as_ref().unwrap_or(&empty);
        let (bound, _) = frame.bind(&action.params, &g.bind);
        if !frame.unlocked(action, &bound)? {
            return Ok(AffordanceEvalResult {
                available: false,
                blocked_reason: Some(
                    g.when_blocked
                        .clone()
                        .unwrap_or_else(|| "当前状态不满足此操作的前置条件".into()),
                ),
                info: None,
                scope: None,
                params: vec![],
            });
        }
        let bounds = parameter_bounds(packs, &action.body);
        let params = action
            .params
            .iter()
            .enumerate()
            .map(|(i, (name, ty))| {
                let (min, max) = bounds.get(&i).copied().unwrap_or_default();
                let mut item = ty.as_str();
                while let Some(inner) =
                    optional(item).or_else(|| item.strip_prefix("list(")?.strip_suffix(')'))
                {
                    item = inner;
                }
                Parameter {
                    name: name.clone(),
                    ty: ty.clone(),
                    required: optional(ty).is_none(),
                    description: g.params.get(name).cloned(),
                    bound_value: bound.get(name).cloned(),
                    enum_values: packs
                        .enums
                        .get(item)
                        .map(|e| e.values.iter().cloned().collect())
                        .unwrap_or_default(),
                    min,
                    max,
                }
            })
            .collect();
        Ok(AffordanceEvalResult {
            available: true,
            blocked_reason: None,
            info: Some(info),
            scope: frame.scope,
            params,
        })
    }
}

// Only a direct parameter assignment implies field bounds. Do not guess from
// matching names or from a parameter used inside an arithmetic expression.
type Bounds = (Option<i64>, Option<i64>);
type ParamBounds = BTreeMap<usize, Bounds>;

fn constrain(bounds: &mut Bounds, (min, max): Bounds) {
    bounds.0 = bounds.0.max(min);
    bounds.1 = bounds.1.into_iter().chain(max).min();
}

fn parameter_bounds(
    packs: &CompiledPackSet,
    body: &[ActionStmt<ExprPlanId, CompTypeId, GraphSpecId>],
) -> ParamBounds {
    let mut result = ParamBounds::new();
    let record = |bounds: &mut ParamBounds, comp: &CompTypeId, field: &str, expr: ExprPlanId| {
        let [ExprOp::LoadSlot(reg, SlotRef::Param(i)), ExprOp::Return(out)] =
            packs.expr_plans[expr as usize].ops.as_slice()
        else {
            return;
        };
        if reg.0 != out.0 {
            return;
        }
        let mut path = field.split('.');
        let Some(mut schema) = packs.comp_schemas[comp].fields.get(path.next().unwrap()) else {
            return;
        };
        for key in path {
            let Some(name) = schema
                .ty
                .strip_prefix("record(")
                .and_then(|s| s.strip_suffix(')'))
            else {
                return;
            };
            let Some(next) = packs.value_types.get(name).and_then(|v| v.fields.get(key)) else {
                return;
            };
            schema = next;
        }
        constrain(
            bounds.entry(usize::from(*i)).or_default(),
            (schema.min, schema.max),
        );
    };
    for stmt in body {
        match stmt {
            ActionStmt::SetField {
                component,
                field,
                value,
                ..
            } => record(&mut result, component, field, *value),
            ActionStmt::Patch {
                component, fields, ..
            } => {
                for (key, expr) in fields {
                    record(&mut result, component, key, *expr);
                }
            }
            ActionStmt::CreateNode { components, .. }
            | ActionStmt::CreateEdge { components, .. } => {
                for (component, fields) in components {
                    for (key, expr) in fields {
                        record(&mut result, component, key, *expr);
                    }
                }
            }
            ActionStmt::Match { arms, .. } => {
                // Do not run selectors in the guide. Only bounds shared by all
                // alternatives apply, and mutually exclusive ranges widen.
                let Some((first, rest)) = arms.split_first() else {
                    continue;
                };
                let mut common = parameter_bounds(packs, first);
                for arm in rest {
                    if common.is_empty() {
                        break;
                    }
                    let other = parameter_bounds(packs, arm);
                    common.retain(|i, (min, max)| {
                        let Some(&(lo, hi)) = other.get(i) else {
                            return false;
                        };
                        *min = (*min).min(lo);
                        *max = max.zip(hi).map(|(a, b)| a.max(b));
                        true
                    });
                }
                for (i, bounds) in common {
                    constrain(result.entry(i).or_default(), bounds);
                }
            }
            _ => {}
        }
    }
    result
}
