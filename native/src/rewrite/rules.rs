use super::program::{checked, Program};
use pyo3::{
    exceptions::PyValueError,
    prelude::*,
    types::{PyDict, PyList},
};
use std::collections::BTreeMap;

struct Selection<'py> {
    bound: Bound<'py, PyAny>,
    cost: i64,
    program: Program,
    writes: BTreeMap<String, String>,
}

impl<'py> Selection<'py> {
    fn load(bound: Bound<'py, PyAny>) -> PyResult<Self> {
        let selection = bound.getattr("selection")?;
        let properties = selection.getattr("properties")?;
        let mut writes = BTreeMap::new();
        for field in selection.getattr("writes")?.try_iter()? {
            let field = field?;
            writes.insert(field.extract()?, properties.get_item(field)?.extract()?);
        }
        Ok(Self {
            cost: selection.getattr("cost")?.extract()?,
            program: Program::load(&bound)?,
            bound,
            writes,
        })
    }
}

struct Change<'py> {
    actor: String,
    field: String,
    target: Bound<'py, PyDict>,
    key: String,
    value: i64,
}

struct Turn<'py> {
    project: Bound<'py, PyAny>,
    witness: Bound<'py, PyAny>,
    conflicts: Bound<'py, PyAny>,
    work: i64,
    remaining: i64,
    limit: i64,
    changes: Vec<Change<'py>>,
}

impl<'py> Turn<'py> {
    fn stage(
        &mut self,
        plan: &Selection<'py>,
        kind: &str,
        actor: &str,
        prefix: &str,
        props: &Bound<'py, PyAny>,
    ) -> PyResult<()> {
        self.work -= plan.cost;
        if self.work < 0 {
            return Err(PyValueError::new_err("规则计算量超限"));
        }
        let projection = self.project.call1((&plan.bound, actor, prefix, props))?;
        let frame = projection.get_item(0)?;
        let slots = projection.get_item(1)?;
        let deltas = plan.program.reduce(&frame, self.limit)?;
        if !self.witness.is_none() {
            self.witness
                .call1((&plan.bound, actor, prefix, &frame, &deltas))?;
        }
        for (field, slot) in &plan.writes {
            let Some(&delta) = deltas.get(slot) else {
                continue;
            };
            let storage = slots.get_item(field)?;
            let before: i64 = frame.get_item(slot)?.extract()?;
            let mut value = i128::from(before) + i128::from(delta);
            // Compare with Python bounds, which need not fit in machine integers.
            let low = storage.get_item(2)?;
            let high = storage.get_item(3)?;
            if !low.is_none() && low.gt(value)? {
                value = low.extract()?;
            }
            if !high.is_none() && high.lt(value)? {
                value = high.extract()?;
            }
            if value == i128::from(before) {
                continue;
            }
            self.remaining -= 1;
            if self.remaining < 0 {
                return Err(PyValueError::new_err("规则变更数量超限"));
            }
            if kind == "character" && self.conflicts.call1((actor, field))?.is_truthy()? {
                return Err(PyValueError::new_err(format!(
                    "规则已结算 {actor}.{field}，请勿重复修改"
                )));
            }
            self.changes.push(Change {
                actor: actor.to_owned(),
                field: format!("{prefix}{field}"),
                target: storage.get_item(0)?.cast_into()?,
                key: storage.get_item(1)?.extract()?,
                value: checked(value, self.limit)?,
            });
        }
        Ok(())
    }

    fn publish(self, py: Python<'py>) -> PyResult<Bound<'py, PyList>> {
        let effects = PyList::empty(py);
        for change in self.changes {
            let row = PyDict::new(py);
            row.set_item("actor", change.actor)?;
            row.set_item("field", change.field)?;
            row.set_item("before", change.target.get_item(&change.key)?)?;
            row.set_item("after", change.value)?;
            change.target.set_item(change.key, change.value)?;
            effects.append(row)?;
        }
        Ok(effects)
    }
}

fn keys(obj: &Bound<'_, PyAny>) -> PyResult<Vec<String>> {
    let mut names: Vec<String> = obj.cast::<PyDict>()?.keys().extract()?;
    names.sort_unstable();
    Ok(names)
}

#[pyfunction]
pub(super) fn settle_rules<'py>(
    state: &Bound<'py, PyAny>,
    plans: &Bound<'py, PyDict>,
    project: Bound<'py, PyAny>,
    witness: Bound<'py, PyAny>,
    conflicts: Bound<'py, PyAny>,
    limits: (i64, i64, i64),
) -> PyResult<Bound<'py, PyList>> {
    let (work, remaining, limit) = limits;
    let mut turn = Turn {
        project,
        witness,
        conflicts,
        work,
        remaining,
        limit,
        changes: Vec::new(),
    };
    for (kind, table) in plans.iter() {
        if table.is_empty()? {
            continue;
        }
        let kind: String = kind.extract()?;
        let mut by_type = BTreeMap::new();
        for (name, bound) in table.cast::<PyDict>()?.iter() {
            by_type.insert(name.extract::<String>()?, Selection::load(bound)?);
        }
        let group = format!("{kind}s");
        let objects = match kind.as_str() {
            "character" | "component" => state.get_item(group)?,
            _ => state.get_item("graph")?.get_item(group)?,
        };
        for key in keys(&objects)? {
            let obj = objects.get_item(&key)?;
            match kind.as_str() {
                "character" => {
                    if let Some(plan) = by_type.get("core.Character") {
                        turn.stage(plan, &kind, &key, "", &obj)?;
                    }
                }
                "component" => {
                    for name in keys(&obj)? {
                        if let Some(plan) = by_type.get(&name) {
                            turn.stage(
                                plan,
                                &kind,
                                &key,
                                &format!("{name}."),
                                &obj.get_item(name)?,
                            )?;
                        }
                    }
                }
                _ => {
                    let name: String = obj.get_item("type")?.extract()?;
                    if let Some(plan) = by_type.get(&name) {
                        turn.stage(
                            plan,
                            &kind,
                            &format!("{kind}:{key}"),
                            "",
                            &obj.get_item("properties")?,
                        )?;
                    }
                }
            }
        }
    }
    turn.publish(state.py())
}
