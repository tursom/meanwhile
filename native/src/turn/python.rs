//! Model access for the in-process host. No JSON round-trip of the world or
//! reuse of objects between executions. Domain exceptions propagate unchanged.

use super::{Balance, Clock, EditScope, Host, Input, Interruption, Reject, RuleWrite};
use pyo3::{
    exceptions::PyValueError,
    prelude::*,
    types::{IntoPyDict, PyDict, PyList, PySet},
};

mod patch;

type Obj<'py> = Bound<'py, PyAny>;

impl From<Reject> for PyErr {
    fn from(error: Reject) -> Self {
        PyValueError::new_err(error.0)
    }
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(execute_turn, m)?)
}

struct Workspace<'py> {
    py: Python<'py>,
    turn: Obj<'py>,
    previous: Obj<'py>,
    state: Obj<'py>,
    request: Obj<'py>,
    recorder: Obj<'py>,
    evolution: Option<Obj<'py>>,
    candidate: Obj<'py>,
    report: Obj<'py>,
}

#[pyfunction]
#[pyo3(signature=(graph, mutation, *, local=false, count_turn=true, recorder=None))]
fn execute_turn<'py>(
    py: Python<'py>,
    graph: Obj<'py>,
    mutation: Obj<'py>,
    local: bool,
    count_turn: bool,
    recorder: Option<Obj<'py>>,
) -> PyResult<Obj<'py>> {
    let turn = py
        .import("domains.world")?
        .call_method1("workspace", (graph, mutation, count_turn, recorder))?;
    let request = turn.getattr("request")?;
    let state = turn.getattr("state")?;
    let fields = request.getattr("model_fields_set")?;
    let input = Input {
        simulation: fields.contains("simulation")?,
        pulse: fields.contains("advance")?,
        evolution: state.get_item("evolution")?.is_truthy()?,
        interrupted_draft: turn.getattr("interrupted_draft")?.extract()?,
        count_turn,
        local,
    };
    state.set_item("step", state.get_item("step")?.add(1)?)?;
    let workspace = Workspace {
        py,
        previous: turn.getattr("previous")?,
        recorder: turn.getattr("recorder")?,
        candidate: state.clone(),
        state,
        turn,
        request,
        evolution: None,
        report: PyDict::new(py).into_any(),
    };
    super::execute(workspace, input)
}

impl<'py> Workspace<'py> {
    fn changes(&self, group: &str) -> PyResult<Obj<'py>> {
        self.request
            .getattr("changes")?
            .call_method1("get", (group, PyDict::new(self.py)))
    }

    fn computed(&self, writes: &Obj<'py>) -> PyResult<()> {
        self.turn
            .getattr("computed")?
            .call_method1("update", (writes,))?;
        Ok(())
    }

    fn plan(&self) -> PyResult<Obj<'py>> {
        self.turn.getattr("actions")
    }

    fn effects(&self) -> PyResult<Obj<'py>> {
        self.turn.getattr("effects")
    }

    fn operations(&self, name: &str) -> PyResult<Obj<'py>> {
        self.state
            .get_item("turn")?
            .call_method1("get", (name, PyList::empty(self.py)))
    }
}

impl<'py> Host for Workspace<'py> {
    type Output = Obj<'py>;
    type Placement = Obj<'py>;
    type Writes = Obj<'py>;

    fn settled(&self, phase: &'static str) -> PyResult<()> {
        if !self.recorder.is_none() {
            self.recorder.call_method1("settled", (phase, &self.turn))?;
        }
        Ok(())
    }

    fn pulse(&self) -> PyResult<()> {
        let receipt = self
            .py
            .import("domains.evolution")?
            .call_method1("play", (&self.state, &self.request))?;
        self.state.set_item("turn", receipt)?;
        if self.state.contains("resources")? {
            self.state
                .get_item("resources")?
                .set_item("events", PyList::empty(self.py))?;
        }
        Ok(())
    }

    fn evolve(&mut self) -> PyResult<Option<Interruption>> {
        let report = self.py.import("domains.evolution")?.call_method1(
            "native",
            (
                self.state.get_item("evolution")?,
                self.request.getattr("minutes")?,
            ),
        )?;
        let stop = if report.get_item("interrupted")?.is_truthy()? {
            Some(Interruption {
                from: report.get_item("from")?.extract()?,
                until: report.get_item("actual_until")?.extract()?,
                reason: report.get_item("reason")?.extract()?,
            })
        } else {
            None
        };
        self.evolution = Some(report);
        Ok(stop)
    }

    fn truncate(&mut self, minutes: u64, reason: String) -> PyResult<()> {
        let draft = PyDict::new(self.py);
        draft.set_item("input", self.request.getattr("input")?)?;
        draft.set_item("minutes", minutes)?;
        draft.set_item("narration", reason)?;
        let start = self.request.getattr("start_clock")?;
        if !start.is_none() {
            draft.set_item("start_clock", start)?;
        }
        self.request = self
            .request
            .get_type()
            .call_method1("model_validate", (draft,))?;
        self.turn.setattr("request", &self.request)
    }

    fn receipt(&self, count_turn: bool) -> PyResult<()> {
        let tracking = self.state.get_item("tracking")?;
        tracking.set_item(
            "turn",
            tracking.get_item("turn")?.add(u8::from(count_turn))?,
        )?;
        let receipt = self.state.get_item("turn")?;
        for key in ["payments", "schedule"] {
            receipt.set_item(key, PyList::empty(self.py))?;
        }
        for key in ["changes", "routes"] {
            receipt.set_item(key, PyDict::new(self.py))?;
        }
        let options = [("mode", "json")].into_py_dict(self.py)?;
        options.set_item("exclude_unset", true)?;
        let data = self.request.call_method("model_dump", (), Some(&options))?;
        receipt.call_method1("update", (data,))?;
        if let Some(report) = &self.evolution {
            receipt.set_item("evolution_report", report)?;
        }
        let people = self.state.get_item("characters")?;
        for (who, edit) in self.changes("characters")?.cast::<PyDict>()? {
            if !people.contains(&who)? {
                return Err(PyValueError::new_err("人物未登记"));
            }
            let fields = people.get_item(&who)?.call_method0("keys")?;
            let invalid = edit.call_method0("keys")?.sub(fields)?;
            if invalid.is_truthy()? {
                let names = self
                    .py
                    .import("builtins")?
                    .call_method1("sorted", (invalid,))?;
                return Err(PyValueError::new_err(format!(
                    "{who} 未挂载对应能力：{names}"
                )));
            }
        }
        Ok(())
    }

    fn clock(&self) -> PyResult<Clock> {
        let world = self.state.get_item("world")?;
        let number = |value: Obj<'py>, reason: &'static str| {
            value
                .extract::<u64>()
                .map_err(|_| PyValueError::new_err(reason))
        };
        Ok(Clock {
            elapsed: number(world.get_item("elapsed_minutes")?, "无效累计分钟")?,
            minutes: number(self.request.getattr("minutes")?, "minutes 应为非负整数")?,
            day: number(world.get_item("day")?, "无效天数")?,
            weekday: world.get_item("weekday")?.extract()?,
            clock: world.get_item("clock")?.extract()?,
            start_clock: self.request.getattr("start_clock")?.extract()?,
        })
    }

    fn expire(&self, deadline: u64) -> PyResult<()> {
        let turn = self.state.get_item("tracking")?.get_item("turn")?;
        let clock = self
            .py
            .import("domains.lifecycle")?
            .call_method1("Clock", (turn, deadline))?;
        self.py
            .import("domains.property_lifecycle")?
            .call_method1("expire", (&self.state, clock))?;
        Ok(())
    }

    fn rules(&self, minutes: u64) -> PyResult<()> {
        let kwargs = [("recorder", &self.recorder)].into_py_dict(self.py)?;
        let effects = self.py.import("domains.rules")?.call_method(
            "settle",
            (&self.state, minutes, self.changes("characters")?),
            Some(&kwargs),
        )?;
        self.turn.setattr("effects", effects)
    }

    fn graph_effects(&self, minutes: u64) -> PyResult<Vec<RuleWrite>> {
        let writes = self.py.import("worldgraph")?.call_method1(
            "settle",
            (self.turn.getattr("graph")?, &self.state, minutes),
        )?;
        self.computed(&writes)?;
        let graph = self.request.getattr("graph")?;
        let properties = graph.getattr("property_edits")?;
        let computed = self.turn.getattr("computed")?;
        let mut claims = Vec::new();
        for row in self.effects()?.cast::<PyList>()? {
            let owner: String = row.get_item("actor")?.extract()?;
            let Some((kind @ ("node" | "edge"), key)) = owner.split_once(':') else {
                continue;
            };
            let field: String = row.get_item("field")?.extract()?;
            claims.push(RuleWrite {
                computed: computed.contains((&owner, &field))?,
                replaced: graph.getattr(format!("{kind}s"))?.contains(key)?,
                edited: properties.contains(&owner)?
                    && properties.get_item(&owner)?.contains(&field)?,
                owner,
                field,
            });
        }
        Ok(claims)
    }

    fn apply_clock(&self, patch: super::ClockPatch) -> PyResult<()> {
        let world = self.state.get_item("world")?;
        world.set_item("day", patch.day)?;
        world.set_item("elapsed_minutes", patch.elapsed_minutes)?;
        if let Some(clock) = patch.clock {
            world.set_item("clock", clock)?;
        }
        if let Some(day) = patch.weekday {
            world.set_item("weekday", day)?;
        }
        if patch.clear_occasion {
            world.set_item("occasion", self.py.None())?;
        }
        Ok(())
    }

    fn open_actions(&self) -> PyResult<()> {
        let kwargs = [("recorder", &self.recorder)].into_py_dict(self.py)?;
        let plan = self.py.import("rewriting")?.call_method(
            "Plan",
            (
                &self.state,
                &self.request,
                self.turn.getattr("computed")?,
                self.effects()?,
            ),
            Some(&kwargs),
        )?;
        self.turn.setattr("actions", plan)
    }

    fn balanced(&self, against: Balance) -> PyResult<bool> {
        let state = match against {
            Balance::Previous => &self.previous,
            Balance::Working => &self.state,
            Balance::Collected => &self.candidate,
        };
        self.plan()?.getattr("balance")?.eq(self
            .py
            .import("rewriting")?
            .call_method1("protected", (state,))?)
    }

    fn due(&self) -> PyResult<Self::Writes> {
        let kwargs = [("recorder", &self.recorder)].into_py_dict(self.py)?;
        kwargs.set_item("run_action", self.plan()?.getattr("run_action")?)?;
        let writes = self.py.import("timers")?.call_method(
            "settle",
            (
                &self.state,
                &self.request,
                self.turn.getattr("computed")?,
                self.effects()?,
            ),
            Some(&kwargs),
        )?;
        self.computed(&writes)?;
        Ok(writes)
    }

    fn actions(&self, timed: Self::Writes) -> PyResult<()> {
        self.computed(&self.plan()?.call_method1("finish", (timed,))?)
    }

    fn remember_identities(&self) -> PyResult<()> {
        let ids = self
            .py
            .import("generations")?
            .call_method1("identities", (&self.state,))?;
        self.turn
            .setattr("identities", self.py.get_type::<PyDict>().call1((ids,))?)
    }

    fn edit_scope(&self) -> PyResult<EditScope> {
        let edits = self.changes("world")?;
        let weekday = edits
            .cast::<PyDict>()?
            .get_item("weekday")?
            .map(|v| {
                if v.is_none() {
                    Ok(String::new())
                } else {
                    v.extract()
                }
            })
            .transpose()?;
        Ok(EditScope {
            actions: self.request.getattr("actions")?.is_truthy()?,
            definitions: self.request.getattr("definitions")?.is_truthy()?,
            weekday,
            weekday_known: !self.state.get_item("world")?.get_item("weekday")?.is_none(),
        })
    }

    fn placement(&self, after_actions: bool) -> PyResult<Self::Placement> {
        if !after_actions {
            return Ok(self.previous.clone());
        }
        self.py.import("domains.world_actions")?.call_method1(
            "_placement",
            (&self.state, self.request.getattr("changes")?),
        )
    }

    fn declare(&self) -> PyResult<()> {
        let registry = self
            .py
            .import("type_system.registry")?
            .call_method1("TypeRegistry", (self.state.get_item("definitions")?,))?;
        registry.call_method1("declare", (self.request.getattr("definitions")?,))?;
        self.py
            .import("type_modules")?
            .call_method1("install_graph", (&self.state,))?;
        Ok(())
    }

    fn target(&self) -> &Self::Value {
        &self.state
    }

    fn manual_edits(&self) -> PyResult<super::edits::Fields<Self::Value>> {
        patch::read(self)
    }

    fn scenes(&self, baseline: Self::Placement) -> PyResult<()> {
        let pending = self.state.get_item("pending")?;
        self.py.import("scenes")?.call_method1(
            "finish",
            (baseline, &self.state, self.request.getattr("changes")?),
        )?;
        if !self.recorder.is_none() {
            self.py
                .import("domains.world_actions")?
                .call_method1("record_schedule", (&self.turn, pending))?;
        }
        Ok(())
    }

    fn poses(&self) -> PyResult<()> {
        let edits = self.changes("characters")?;
        let previous = self.previous.get_item("characters")?;
        for (who, person) in self.state.get_item("characters")?.cast::<PyDict>()? {
            if !person.contains("pose")? {
                continue;
            }
            let edit = edits.call_method1("get", (&who, PyDict::new(self.py)))?;
            if !edit.contains("pose_brief")?
                && (edit.contains("pose")?
                    || person
                        .get_item("pose")?
                        .ne(previous.get_item(&who)?.get_item("pose")?)?)
            {
                person.set_item("pose_brief", self.py.None())?;
            }
        }
        Ok(())
    }

    fn graph_edits(&self) -> PyResult<()> {
        self.request.getattr("graph")?.call_method1(
            "_apply",
            (
                self.state.get_item("graph")?,
                self.state.get_item("definitions")?,
            ),
        )?;
        Ok(())
    }

    fn remove_orphans(&self) -> PyResult<()> {
        self.py
            .import("type_modules")?
            .call_method1("remove_orphans", (&self.state,))?;
        Ok(())
    }

    fn components(&self) -> PyResult<()> {
        self.py.import("type_modules")?.call_method1(
            "apply_components",
            (
                &self.state,
                self.request.getattr("components")?,
                self.effects()?,
            ),
        )?;
        Ok(())
    }

    fn timed_components(&self, minutes: u64) -> PyResult<Self::Writes> {
        let writes = self
            .py
            .import("stdlib")?
            .call_method1("settle_time", (&self.state, minutes, self.effects()?))?;
        self.computed(&writes)?;
        Ok(writes)
    }

    fn resources(&self, timed: Self::Writes) -> PyResult<Vec<String>> {
        let effects = self.effects()?;
        let start = effects.len()?;
        let kwargs = [("timed", timed)].into_py_dict(self.py)?;
        self.py.import("resource_runtime")?.call_method(
            "settle",
            (&self.state, self.operations("invoke")?, &effects),
            Some(&kwargs),
        )?;
        (start..effects.len()?)
            .map(|i| effects.get_item(i)?.get_item("actor")?.extract())
            .collect()
    }

    fn reconcile(&self) -> PyResult<()> {
        self.computed(
            &self
                .py
                .import("stdlib")?
                .call_method1("settle_time", (&self.state, 0))?,
        )
    }

    fn composition(&self) -> PyResult<()> {
        self.py
            .import("composition")?
            .call_method1("finish", (&self.previous, &self.state, &self.request))?;
        Ok(())
    }

    fn has_rewrite(&self, key: &'static str) -> PyResult<bool> {
        self.state.get_item("rewrites")?.get_item(key)?.is_truthy()
    }

    fn constraints(&self) -> PyResult<()> {
        let kwargs = [("plan", self.plan()?)].into_py_dict(self.py)?;
        self.py.import("relation_constraints")?.call_method(
            "finish",
            (&self.previous, &self.state, &self.request),
            Some(&kwargs),
        )?;
        Ok(())
    }

    fn generations(&self) -> PyResult<()> {
        self.py
            .import("generations")?
            .call_method1("advance", (&self.state, self.turn.getattr("identities")?))?;
        Ok(())
    }

    fn bind_timers(&self) -> PyResult<()> {
        let pending = if self.recorder.is_none() {
            None
        } else {
            Some(
                self.py
                    .get_type::<PySet>()
                    .call1((self.state.get_item("timers")?,))?,
            )
        };
        self.py.import("timers")?.call_method1(
            "finish",
            (&self.previous, &self.state, self.request.getattr("timers")?),
        )?;
        if let Some(pending) = pending {
            self.py
                .import("domains.world_actions")?
                .call_method1("record_timers", (&self.turn, pending))?;
        }
        Ok(())
    }

    fn widgets(&self) -> PyResult<()> {
        let widgets = self.state.get_item("view_widgets")?;
        for (key, widget) in self.request.getattr("view_widgets")?.cast::<PyDict>()? {
            if widgets.contains(&key)? {
                return Err(PyValueError::new_err(format!(
                    "临场视图不能重复定义：{key}"
                )));
            }
            let kwargs = [("exclude_defaults", true)].into_py_dict(self.py)?;
            widgets.set_item(key, widget.call_method("model_dump", (), Some(&kwargs))?)?;
        }
        Ok(())
    }

    fn project(&self) -> PyResult<()> {
        let graph = self.state.get_item("graph")?;
        let old = self
            .py
            .get_type::<PySet>()
            .call1((graph.get_item("events")?,))?;
        self.py
            .import("action_projection")?
            .call_method1("project", (&self.state,))?;
        let added = graph.get_item("events")?.call_method0("keys")?.sub(old)?;
        let counters = self.state.get_item("generations")?;
        for key in added.try_iter()? {
            let name = format!("event:{}", key?);
            let next = counters.call_method1("get", (&name, 0))?.add(1)?;
            counters.set_item(name, next)?;
        }
        Ok(())
    }

    fn has_author(&self) -> PyResult<bool> {
        self.state.contains("author")
    }
    fn has_status_edits(&self) -> PyResult<bool> {
        self.request.getattr("status_values")?.is_truthy()
    }

    fn statuses(&self) -> PyResult<()> {
        let kwargs = [("recorder", &self.recorder)].into_py_dict(self.py)?;
        let writes = self.py.import("authoring")?.call_method(
            "settle",
            (
                &self.previous,
                &self.state,
                self.request.getattr("status_values")?,
            ),
            Some(&kwargs),
        )?;
        self.computed(&writes)
    }

    fn render(&self) -> PyResult<()> {
        self.py
            .import("domains.world")?
            .call_method1("render", (&self.turn,))?;
        Ok(())
    }

    fn waiting(&self) -> PyResult<bool> {
        Ok(self.state.contains("resources")?
            && self
                .state
                .get_item("resources")?
                .call_method1("get", ("waiting",))?
                .is_truthy()?)
    }

    fn requested_arrivals(&self) -> PyResult<bool> {
        self.state.get_item("turn")?.contains("arrivals")
    }

    fn arrive(&self) -> PyResult<()> {
        self.py
            .import("casting")?
            .call_method1("arrive", (&self.state, self.operations("arrivals")?))?;
        Ok(())
    }

    fn validate(&mut self, local: bool, with_writes: bool) -> PyResult<()> {
        let kwargs = [("local", local)].into_py_dict(self.py)?;
        if with_writes {
            kwargs.set_item("writes", self.turn.call_method0("writes")?)?;
        }
        self.candidate = self.py.import("state")?.call_method(
            "_validated",
            (&self.candidate,),
            Some(&kwargs),
        )?;
        Ok(())
    }

    fn update_lifetimes(&self) -> PyResult<()> {
        self.py
            .import("domains.lifecycle")?
            .call_method1("update", (&self.previous, &self.candidate, &self.request))?;
        Ok(())
    }

    fn index(&self) -> PyResult<Self::Output> {
        self.py
            .import("worldgraph")?
            .getattr("WorldGraph")?
            .call_method1("_from_validated", (&self.candidate,))
    }

    fn collect(&mut self) -> PyResult<bool> {
        let kwargs =
            [("previous", &self.previous), ("request", &self.request)].into_py_dict(self.py)?;
        kwargs.set_item("plan", self.plan()?)?;
        self.report = self.py.import("domains.lifecycle")?.call_method(
            "collect",
            (&self.candidate,),
            Some(&kwargs),
        )?;
        self.report.get_item("removed")?.is_truthy()
    }

    fn finish(self, result: Self::Output) -> PyResult<Self::Output> {
        self.py
            .import("domains.world")?
            .call_method1("result", (self.turn, result, self.report))
    }
}
