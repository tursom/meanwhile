//! One invocation at a time: the next action sees all prior effects, including
//! generation changes. The host owns authorization, domain adapters and traces.
use crate::actions::{self, Claim};
use pyo3::{
    exceptions::PyValueError,
    prelude::*,
    types::{PyDict, PySet},
};
use std::collections::BTreeSet;

type Claims = BTreeSet<Claim>;
type Obj<'py> = Bound<'py, PyAny>;

#[pyfunction]
pub(super) fn rewrite_dispatch<'py>(
    state: &Obj<'py>,
    action: &Obj<'py>,
    trace: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = state.py();
    let name = action.get_item("type")?;
    let building = py.import("building_actions")?;
    if building.getattr("actions")?.contains(&name)? {
        return building.call_method1("execute", (state, action));
    }
    if name.eq("economy.Pay")? {
        return py
            .import("rewriting")?
            .call_method1("_payment", (state, action));
    }
    let traced = |module: &str| {
        let kwargs = PyDict::new(py);
        kwargs.set_item("trace", trace)?;
        py.import(module)?
            .call_method("execute", (state, action), Some(&kwargs))
    };
    if state
        .get_item("rewrites")?
        .get_item("transforms")?
        .contains(&name)?
    {
        return traced("transforms");
    }
    let composition = py.import("composition")?;
    let effects = if composition.getattr("actions")?.contains(&name)? {
        composition.call_method1("action", (state, action))?
    } else if py
        .import("spatial_actions")?
        .getattr("actions")?
        .contains(&name)?
    {
        traced("spatial_actions")?
    } else if py
        .import("domain_actions")?
        .getattr("actions")?
        .contains(&name)?
    {
        py.import("domain_actions")?
            .call_method1("execute", (state, action))?
    } else {
        return py
            .import("rewriting")?
            .call_method1("_standard", (state, action));
    };
    let result = PyDict::new(py);
    result.set_item("effects", effects)?;
    Ok(result.into_any())
}

fn claims(rows: &Obj<'_>) -> PyResult<Claims> {
    rows.try_iter()?.map(|row| row?.extract()).collect()
}

fn dependencies(spec: &Obj<'_>, roles: &Obj<'_>, graph: &Obj<'_>) -> PyResult<Claims> {
    let mut reads = Claims::new();
    if !spec.is_truthy()? {
        return Ok(reads);
    }
    if !roles
        .call_method0("keys")?
        .eq(spec.get_item("roles")?.call_method0("keys")?)?
    {
        return Err(PyValueError::new_err("变换角色不完整或多余"));
    }
    if !spec.contains("require")? {
        return Ok(reads);
    }
    for condition in spec.get_item("require")?.try_iter()? {
        let edge = condition?.get_item("edge")?;
        let kind: String = edge.get_item("type")?.extract()?;
        let source: String = roles.get_item(edge.get_item("source")?)?.extract()?;
        let target: String = roles.get_item(edge.get_item("target")?)?.extract()?;
        let mut read = |owner: &str, name: &str| {
            reads.insert((owner.into(), name.into()));
        };
        match kind.as_str() {
            "core.Carries" => {
                read(&source, "inventory");
                read(&target, "location");
            }
            "core.LocatedIn" | "core.Placed" => {
                read(
                    &source,
                    if source.starts_with("character:") {
                        "spatial"
                    } else {
                        "location"
                    },
                );
            }
            "core.Gaze" => {
                read(&source, "gaze");
                read(&source, "spatial");
                read(&target, "spatial");
            }
            "core.PartOf" => read(&source, "parent"),
            _ => {
                for (id, row) in graph.get_item("edges")?.cast::<PyDict>()?.iter() {
                    if row.get_item("type")?.eq(&kind)?
                        && row.get_item("source")?.eq(&source)?
                        && row.get_item("target")?.eq(&target)?
                    {
                        read(&format!("edge:{id}"), "*");
                    }
                }
            }
        }
    }
    Ok(reads)
}

fn structural(name: &str, spec: &Obj<'_>) -> PyResult<bool> {
    if name.starts_with("composition.") {
        return Ok(true);
    }
    if spec.is_truthy()? {
        for effect in spec.get_item("effects")?.try_iter()? {
            if effect?.contains("transfer")? {
                return Ok(true);
            }
        }
    }
    Ok(false)
}

struct Queue<'py> {
    plan: Obj<'py>,
    state: Obj<'py>,
    host: Obj<'py>,
    building: Obj<'py>,
    recorder: Obj<'py>,
}

impl<'py> Queue<'py> {
    fn new(plan: Obj<'py>) -> PyResult<Self> {
        let host = plan.py().import("rewriting")?.into_any();
        Ok(Self {
            state: plan.getattr("state")?,
            building: host.getattr("building_actions")?,
            recorder: plan.getattr("recorder")?,
            host,
            plan,
        })
    }

    fn balance(&self, transform: bool, building: bool) -> PyResult<()> {
        let after = self.host.call_method1("protected", (&self.state,))?;
        let before = self.plan.getattr("balance")?;
        if !transform && !after.get_item(0)?.eq(before.get_item(0)?)? {
            return Err(PyValueError::new_err("受管存量只能通过守恒转移变更"));
        }
        if !building && !after.get_item(1)?.eq(before.get_item(1)?)? {
            return Err(PyValueError::new_err("受管物品只能通过构建动作变更"));
        }
        self.plan.setattr("balance", after)
    }

    fn record(&self, action: &Obj<'py>, at: &Obj<'py>, key: &str) -> PyResult<()> {
        let ids = self.plan.getattr("ids")?;
        if ids.contains(key)? {
            return Err(PyValueError::new_err(format!("本轮动作 ID 重复：{key}")));
        }
        ids.cast::<PySet>()?.add(key)?;
        let state = &self.state;
        let name: String = action.get_item("type")?.extract()?;
        let mut roles = action.get_item("roles")?;
        let observed = self.plan.getattr("observed_actions")?.contains(&name)?;
        // The optional local interlocutor is bound on the receipt, not a new
        // input to the story's pinned two-role transform.
        let directed = observed && name == "speech.Say" && roles.contains("addressee")?;
        let dispatch = if directed {
            let row = action.call_method0("copy")?;
            let core = roles.call_method0("copy")?;
            core.del_item("addressee")?;
            row.set_item("roles", core)?;
            row
        } else {
            action.clone()
        };
        let spec = state
            .get_item("rewrites")?
            .get_item("transforms")?
            .call_method1("get", (&name,))?;
        let graph = state.get_item("graph")?;
        let mut reads = dependencies(&spec, &dispatch.get_item("roles")?, &graph)?;
        if directed {
            reads.insert((roles.get_item("addressee")?.extract()?, "spatial".into()));
        }
        let all_reads = self.plan.getattr("reads")?;
        all_reads.call_method1("update", (&reads,))?;
        let building = self.building.getattr("actions")?.contains(&name)?;
        let structural = structural(&name, &spec)?;
        let generations = self.host.getattr("generations")?;
        let bound = generations.call_method1("bind", (state, action))?;
        let creates = self.building.getattr("MATERIALIZE")?.eq(&name)?
            || self.building.getattr("PROCESS")?.eq(&name)?;
        let identities = (structural || creates)
            .then(|| self.host.call_method1("_identities", (state,)))
            .transpose()?;
        let recording = !self.recorder.is_none();
        let trace = if recording {
            self.host.call_method0("_ActionTrace")?
        } else {
            state.py().None().into_bound(state.py())
        };
        let before = PyDict::new(state.py());
        if structural {
            for group in ["nodes", "edges"] {
                before.set_item(group, graph.get_item(group)?.call_method0("copy")?)?;
            }
        }
        let old = (recording && structural)
            .then(|| state.get_item("generations")?.call_method0("copy"))
            .transpose()?;
        let result = rewrite_dispatch(state, &dispatch, &trace)?;
        if let Some(previous) = identities {
            generations.call_method1("advance", (state, previous))?;
            if name == "composition.Attach" {
                bound.set_item(
                    "part",
                    state
                        .get_item("generations")?
                        .get_item(roles.get_item("part")?)?,
                )?;
            }
        }
        if building {
            let extra = result.get_item("reads")?;
            all_reads.call_method1("update", (&extra,))?;
            reads.extend(claims(&extra)?);
            if let Some(created) = result.cast::<PyDict>()?.get_item("created")? {
                let (role, owner): (String, String) = created.extract()?;
                roles = roles.call_method0("copy")?;
                roles.set_item(&role, &owner)?;
                let generation = state.get_item("generations")?.get_item(&owner)?;
                bound.set_item(&role, &generation)?;
                let captured = result.get_item("captured")?;
                captured.set_item(&role, &owner)?;
                captured.set_item("generation", generation)?;
            }
        }
        let mut writes = Claims::new();
        if structural {
            writes = claims(
                &self
                    .host
                    .call_method1("_structural_changes", (&before, &graph))?,
            )?;
            if let Some(old) = old {
                trace.call_method1(
                    "structure",
                    (&before, graph, old, state.get_item("generations")?, &writes),
                )?;
            }
        }
        for effect in result.get_item("effects")?.try_iter()? {
            let effect = effect?;
            if effect.contains("owner")? && effect.contains("field")? {
                writes.insert((
                    effect.get_item("owner")?.extract()?,
                    effect.get_item("field")?.extract()?,
                ));
            }
        }
        let group = if key.starts_with("@timer/") {
            "scheduled"
        } else {
            "writes"
        };
        self.plan
            .getattr(group)?
            .call_method1("update", (&writes,))?;
        self.balance(spec.is_truthy()?, building)?;
        let outcome = self
            .host
            .call_method1("_outcome", (key, at, action, result, roles, bound))?;
        self.plan
            .getattr("outcomes")?
            .call_method1("append", (&outcome,))?;
        if observed {
            self.plan.call_method1("_observe", (key, outcome))?;
        }
        if recording {
            self.plan
                .call_method1("_witness", (trace, action, key, at, reads, writes))?;
        }
        Ok(())
    }

    fn check_roles(&self, roles: &Obj<'_>, manual: &Claims) -> PyResult<()> {
        let roles = roles.cast::<PyDict>()?;
        if let Some(actor) = roles.get_item("actor")? {
            let actor: String = actor.extract()?;
            let valid = match actor.strip_prefix("character:") {
                Some(who) => self.state.get_item("characters")?.contains(who)?,
                None => false,
            };
            if !valid {
                return Err(PyValueError::new_err("无效行动者"));
            }
        }
        for (_, owner) in roles.iter() {
            if manual.contains(&(owner.extract()?, "*".into())) {
                return Err(PyValueError::new_err("动作角色不能同时被整体替换"));
            }
        }
        Ok(())
    }

    fn finish(&self, timed: &Obj<'_>) -> PyResult<Obj<'py>> {
        self.plan.call_method0("guard")?;
        let request = self.plan.getattr("request")?;
        let now = self.state.get_item("world")?.get_item("elapsed_minutes")?;
        let enabled = self
            .building
            .call_method1("enabled", (&self.state,))?
            .is_truthy()?;
        let allocated = enabled
            .then(|| {
                self.building
                    .call_method1("reserve", (&self.state, &request))
            })
            .transpose()?;
        let actions = request.getattr("actions")?;
        let scheduled = self.plan.getattr("scheduled")?;
        let writes = self.plan.getattr("writes")?;
        let manual = || claims(&self.host.call_method1("_manual", (&request,))?);
        let mut edits = None;
        if actions.is_truthy()? {
            let fields = manual()?;
            for action in actions.try_iter()? {
                let action = action?;
                self.check_roles(&action.getattr("roles")?, &fields)?;
                let row = action.call_method0("model_dump")?;
                self.record(&row, &now, &row.get_item("id")?.extract::<String>()?)?;
            }
            edits = Some(fields);
        }
        if let Some(allocated) = allocated {
            self.building
                .call_method1("check_manual", (&self.state, &request, allocated))?;
        }
        // A legacy payment is an ordered suffix, not an ordinary manual action.
        if edits.is_some() || scheduled.is_truthy()? {
            let fields = match edits.take() {
                Some(rows) => rows,
                None => manual()?,
            };
            let mut forbidden = claims(&self.plan.getattr("auto")?)?;
            forbidden.extend(claims(timed)?);
            forbidden.extend(fields.iter().cloned());
            let list =
                |rows: &Obj<'_>| Ok::<Vec<Claim>, PyErr>(claims(rows)?.into_iter().collect());
            actions::validate(
                list(&writes)?,
                list(&scheduled)?,
                list(&self.plan.getattr("reads")?)?,
                forbidden.into_iter().collect(),
            )
            .map_err(PyValueError::new_err)?;
            edits = Some(fields);
        }
        let payments = self.state.get_item("turn")?.get_item("payments")?;
        for (n, row) in payments.try_iter()?.enumerate() {
            self.record(&payment(&row?)?, &now, &format!("@payment/{n}"))?;
        }
        if !self.recorder.is_none() {
            let mut order = Vec::new();
            for row in self.plan.getattr("outcomes")?.try_iter()? {
                let row = row?;
                order.push((row.get_item("id")?, row.get_item("at")?));
            }
            self.recorder
                .call_method1("record", ("dispatch", "order", order))?;
            let mut targets = claims(&self.plan.getattr("_claims")?)?;
            if !targets.is_empty() || payments.is_truthy()? {
                targets.extend(claims(&writes)?);
                let fields = match edits {
                    Some(rows) => rows,
                    None => manual()?,
                };
                let overlaps =
                    actions::overlaps(fields.into_iter().collect(), targets.into_iter().collect());
                self.recorder
                    .call_method1("record", ("dispatch", "overrides", overlaps))?;
            }
        }
        writes.call_method1("union", (scheduled,))
    }
}

fn payment<'py>(row: &Obj<'py>) -> PyResult<Obj<'py>> {
    let roles = PyDict::new(row.py());
    for (role, field) in [("actor", "from"), ("recipient", "to")] {
        let person: String = row.get_item(field)?.extract()?;
        roles.set_item(
            role,
            if person == "external" {
                person
            } else {
                format!("character:{person}")
            },
        )?;
    }
    let params = PyDict::new(row.py());
    for field in ["amount", "reason"] {
        params.set_item(field, row.get_item(field)?)?;
    }
    let action = PyDict::new(row.py());
    action.set_item("type", "economy.Pay")?;
    action.set_item("roles", roles)?;
    action.set_item("params", params)?;
    Ok(action.into_any())
}

#[pyfunction]
pub(super) fn rewrite_record<'py>(
    plan: Obj<'py>,
    action: Obj<'py>,
    at: Obj<'py>,
    key: Option<String>,
) -> PyResult<()> {
    let key = match key.filter(|s| !s.is_empty()) {
        Some(key) => key,
        None => action.get_item("id")?.extract()?,
    };
    Queue::new(plan)?.record(&action, &at, &key)
}

#[pyfunction]
pub(super) fn rewrite_finish<'py>(plan: Obj<'py>, timed: Obj<'py>) -> PyResult<Obj<'py>> {
    Queue::new(plan)?.finish(&timed)
}
