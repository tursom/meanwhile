use super::*;
use pyo3::types::IntoPyDict;

// Keep a missing field distinct from a present null in trial receipts.
#[pyfunction]
pub(super) fn spatial_assign<'py>(
    props: &Obj<'py>,
    key: &Obj<'py>,
    value: &Obj<'py>,
    tracing: bool,
) -> PyResult<Option<Dict<'py>>> {
    let change = if tracing {
        let change = PyDict::new(props.py());
        change.set_item("after", value)?;
        if let Some(before) = props.cast::<PyDict>()?.get_item(key)? {
            change.set_item("before", before)?;
        }
        Some(change)
    } else {
        None
    };
    props.set_item(key, value)?;
    Ok(change)
}

#[pyfunction]
pub(super) fn spatial_task<'py>(
    state: &Obj<'py>,
    task: &Obj<'py>,
    kind: &str,
    apply: bool,
    tracing: bool,
    positions: Option<&Dict<'py>>,
) -> PyResult<Option<Dict<'py>>> {
    let py = state.py();
    let scene = task.get_item("scene")?;
    let target = get(task, "target")?;
    let value = task.get_item("value")?;
    match kind {
        "facility" => {
            let room = state.get_item("scenes")?.get_item(scene)?;
            let fixtures = optional_map(&room, "facilities")?;
            if !fixtures.contains(&target)? {
                if !apply {
                    return Err(PyValueError::new_err("设施不在任务场景"));
                }
            } else if apply {
                return spatial_assign(&fixtures, &target, &value, tracing);
            }
        }
        "lighting" => {
            if !target.is_none() {
                return Err(PyValueError::new_err("灯光任务无需指定目标"));
            }
            if apply {
                let room = state.get_item("scenes")?.get_item(scene)?;
                let env = optional_map(&room, "environment")?.copy()?;
                room.set_item("environment", &env)?;
                return spatial_assign(&env, &PyString::new(py, "lighting"), &value, tracing);
            }
        }
        "pose" => {
            let people = map(state, "characters")?;
            let person = people.get_item(&target)?;
            if apply {
                if let Some(person) = person {
                    if person.contains("pose")? && position(&people, &target)?.eq(scene)? {
                        return spatial_assign(
                            &person,
                            &PyString::new(py, "pose"),
                            &value,
                            tracing,
                        );
                    }
                }
            } else {
                if !position(&people, &target)?.eq(scene)? {
                    return Err(PyValueError::new_err("人物不在任务场景"));
                }
                if !people.as_any().get_item(target)?.contains("pose")? {
                    return Err(PyValueError::new_err("任务目标没有 pose 字段"));
                }
            }
        }
        "temperature" => {
            let positions = positions.ok_or_else(|| PyValueError::new_err("缺少物品位置"))?;
            let here = matches!(positions.get_item(&target)?, Some(room) if room.eq(scene)?);
            let text = value.extract::<String>()?;
            let digits = text.strip_prefix('-').unwrap_or(&text);
            if !(1..=4).contains(&digits.len()) || !digits.bytes().all(|c| c.is_ascii_digit()) {
                return Err(PyValueError::new_err("温度须填整数文本"));
            }
            if apply && here {
                let item = state.get_item("items")?.get_item(target)?;
                let temp = text
                    .parse::<i32>()
                    .map_err(|_| PyValueError::new_err("温度须填整数文本"))?;
                return spatial_assign(
                    &item,
                    &PyString::new(py, "temperature"),
                    &temp.into_pyobject(py)?.into_any(),
                    tracing,
                );
            }
            if !apply && !here {
                return Err(PyValueError::new_err("物品不在任务场景"));
            }
        }
        _ => return Err(PyValueError::new_err("未知场景任务")),
    }
    Ok(None)
}

#[pyfunction]
pub(super) fn spatial_schedule(
    state: &Obj<'_>,
    tasks: &Obj<'_>,
    handlers: &Obj<'_>,
) -> PyResult<()> {
    if !tasks.is_truthy()? {
        return Ok(());
    }
    let py = state.py();
    let now = state.get_item("world")?.get_item("elapsed_minutes")?;
    let pending = state.get_item("pending")?;
    let seen = PySet::empty(py)?;
    for event in pending.cast::<PyList>()? {
        let slot = handlers.call_method1("slot", (event.get_item("task")?,))?;
        seen.add((event.get_item("due")?, slot))?;
    }
    let validate = [("apply", false)].into_py_dict(py)?;
    for task in tasks.try_iter()? {
        let task = task?;
        handlers.call_method("run", (&task,), Some(&validate))?;
        let due = now.add(task.get_item("after")?)?;
        let slot = handlers.call_method1("slot", (&task,))?;
        if seen.contains((&due, &slot))? {
            return Err(PyValueError::new_err(format!(
                "场景定时任务冲突：{due} {slot}"
            )));
        }
        seen.add((&due, slot))?;
        let event = [("due", due), ("task", task)].into_py_dict(py)?;
        pending.cast::<PyList>()?.append(event)?;
    }
    // The caller may hold this list. Sort it in place and preserve ties, even
    // for deadlines beyond the machine integer range.
    let key = py
        .import("operator")?
        .call_method1("itemgetter", ("due",))?;
    pending.call_method("sort", (), Some(&[("key", key)].into_py_dict(py)?))?;
    Ok(())
}

#[pyfunction]
pub(super) fn spatial_finish<'py>(
    previous: &Obj<'py>,
    state: &Obj<'py>,
    changes: &Obj<'py>,
) -> PyResult<()> {
    let py = state.py();
    let now = state.get_item("world")?.get_item("elapsed_minutes")?;
    let scenes = state.get_item("scenes")?;
    let people = map(state, "characters")?;
    let touched = PySet::empty(py)?;
    for (who, _) in &people {
        let here = position(&people, &who)?;
        if !here.is_none() {
            touched.add(here)?;
        }
    }
    for (key, _) in optional_map(changes, "scenes")? {
        let room = scenes.get_item(&key)?;
        if !room.contains("name")? || !room.get_item("name")?.call_method0("strip")?.is_truthy()? {
            return Err(PyValueError::new_err("新场景需要名称"));
        }
        touched.add(key)?;
    }
    let routes = map(&state.get_item("turn")?, "routes")?;
    let positions = movement::settle(previous, state, &routes, changes, None, &touched)?;
    for key in touched {
        scenes.get_item(key)?.set_item("last_updated", &now)?;
    }

    // Turn recording retains the prior queue. Never prune it in place.
    let kept = PyList::empty(py);
    for event in state.get_item("pending")?.cast::<PyList>()? {
        let task = event.get_item("task")?;
        let target = task.get_item("target")?;
        let still_here = match task.get_item("kind")?.extract::<String>()?.as_str() {
            "pose" => position(&people, &target)?.eq(task.get_item("scene")?)?,
            "temperature" => {
                matches!(positions.get_item(target)?, Some(room) if room.eq(task.get_item("scene")?)?)
            }
            _ => true,
        };
        if still_here {
            kept.append(event)?;
        }
    }
    state.set_item("pending", kept)
}
