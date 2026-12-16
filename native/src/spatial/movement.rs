use super::*;

#[pyfunction]
pub(super) fn spatial_graph<'py>(state: &Obj<'py>) -> PyResult<Dict<'py>> {
    let links = PyDict::new(state.py());
    for (room, _) in map(state, "scenes")? {
        links.set_item(room, PyDict::new(state.py()))?;
    }
    for (key, edge) in map(state, "passages")? {
        let a = get(&edge, "a")?;
        let b = get(&edge, "b")?;
        if !links.contains(&a)? || !links.contains(&b)? || a.eq(&b)? {
            return Err(PyValueError::new_err(format!("通道端点无效：{key}")));
        }
        let exits = links.as_any().get_item(&a)?;
        if exits.contains(&b)? {
            return Err(PyValueError::new_err(format!("重复通道：{a} 与 {b}")));
        }
        let door = get(&edge, "door")?;
        if !(door.eq("open")? || door.eq("closed")? || door.eq("locked")?) {
            return Err(PyValueError::new_err(format!("通道缺少有效门状态：{key}")));
        }
        exits.set_item(&b, &key)?;
        links.as_any().get_item(b)?.set_item(a, key)?;
    }
    Ok(links)
}

fn transitions(previous: &Obj<'_>, passages: &Dict<'_>, edits: &Dict<'_>) -> PyResult<()> {
    for (who, edit) in edits {
        if edit.contains("spatial")?
            && (!previous
                .get_item("characters")?
                .get_item(&who)?
                .contains("spatial")?
                || edit.get_item("spatial")?.contains("scene")?)
        {
            return Err(PyValueError::new_err(format!("{who} 不能直接设置位置")));
        }
    }
    for (key, old) in map(previous, "passages")? {
        let edge = passages
            .get_item(key)?
            .ok_or_else(|| PyValueError::new_err("已有通道不能移除"))?;
        for side in ["a", "b"] {
            if !old.get_item(side)?.eq(edge.get_item(side)?)? {
                return Err(PyValueError::new_err("已有通道不能改接"));
            }
        }
        if old.get_item("door")?.eq("locked")? && edge.get_item("door")?.eq("open")? {
            return Err(PyValueError::new_err("锁门需先解锁至 closed"));
        }
    }
    Ok(())
}

// Replace the entire spatial record: staged actions share nested fields with
// the baseline. Claims include implicit writes even on round trips.
fn arrive<'py>(person: &Obj<'py>, edits: &Obj<'py>, here: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = person.py();
    let spatial = PyDict::new(py);
    spatial.set_item("scene", here)?;
    for field in ["anchor", "facing", "covered_by"] {
        spatial.set_item(field, py.None())?;
    }
    if let Some(patch) = edits.cast::<PyDict>()?.get_item("spatial")? {
        spatial.update(patch.cast()?)?;
    }
    let moved = PyDict::new(py);
    moved.set_item("spatial", spatial)?;
    for field in ["posture", "gaze_scene"] {
        if person.contains(field)? && !edits.contains(field)? {
            moved.set_item(field, py.None())?;
        }
    }
    if person.contains("pose")? && !edits.contains("pose")? {
        moved.set_item("pose", "刚刚抵达。")?;
        if person.contains("pose_brief")? && !edits.contains("pose_brief")? {
            moved.set_item("pose_brief", py.None())?;
        }
    }
    person.cast::<PyDict>()?.update(moved.as_mapping())?;
    Ok(moved)
}

#[pyfunction]
#[pyo3(signature = (previous, state, routes, changes, *, trace=None))]
pub(super) fn spatial_move(
    previous: &Obj<'_>,
    state: &Obj<'_>,
    routes: &Dict<'_>,
    changes: &Obj<'_>,
    trace: Option<&Obj<'_>>,
) -> PyResult<()> {
    let py = state.py();
    let links = spatial_graph(state)?;
    let passages = map(state, "passages")?;
    let people = map(state, "characters")?;
    let edits = optional_map(changes, "characters")?;
    transitions(previous, &passages, &edits)?;
    for (who, route) in routes {
        let mut here = position(&people, &who)?;
        if !links.contains(&here)? {
            return Err(PyValueError::new_err(format!("{who} 没有可移动的起点")));
        }
        if !route.is_truthy()? {
            return Err(PyValueError::new_err("移动路线不能为空"));
        }
        for dest in route.try_iter()? {
            let dest = dest?;
            let exits = links.as_any().get_item(&here)?;
            let passage = exits.cast::<PyDict>()?.get_item(&dest)?;
            let blocked = || PyValueError::new_err(format!("{here} 到 {dest} 没有打开的通道"));
            let key = passage.ok_or_else(blocked)?;
            if !key.is_truthy()?
                || !passages
                    .as_any()
                    .get_item(&key)?
                    .get_item("door")?
                    .eq("open")?
            {
                return Err(blocked());
            }
            if let Some(trace) = trace {
                let id = format!("passage:{key}");
                let generation = state.get_item("generations")?.get_item(&id)?;
                let path = trace
                    .getattr("result")?
                    .call_method1("setdefault", ("route", PyList::empty(py)))?;
                path.cast::<PyList>()?
                    .append((&here, id, generation, &dest))?;
            }
            here = dest;
        }
        let edit = edits
            .get_item(&who)?
            .unwrap_or_else(|| PyDict::new(py).into_any());
        let moved = arrive(&people.as_any().get_item(&who)?, &edit, &here)?;
        if let Some(trace) = trace {
            let claims = trace.getattr("claims")?;
            let owner = format!("character:{who}");
            for (field, _) in moved {
                claims.cast::<PySet>()?.add((&owner, field))?;
            }
        }
    }
    // Resolve gazes after all arrivals, not in route order.
    for (who, person) in &people {
        let gaze = get(&person, "gaze")?;
        if !gaze.is_truthy()? {
            continue;
        }
        if let Some(patch) = edits.get_item(&who)? {
            if patch.contains("gaze")? {
                continue;
            }
        }
        let here = position(&people, &who)?;
        if here.is_none() || !here.eq(position(&people, &gaze)?)? {
            person.set_item("gaze", py.None())?;
        }
    }
    spatial_sync(state)
}

pub(super) fn settle<'py>(
    previous: &Obj<'py>,
    state: &Obj<'py>,
    routes: &Dict<'py>,
    changes: &Obj<'py>,
    trace: Option<&Obj<'py>>,
    touched: &Bound<'py, PySet>,
) -> PyResult<Dict<'py>> {
    let people = map(state, "characters")?;
    for (who, _) in routes {
        touched.add(position(&people, &who)?)?;
    }
    spatial_move(previous, state, routes, changes, trace)?;
    let rooms = items::relocate(previous, state, changes, routes)?;
    for (_, route) in routes {
        for room in route.try_iter()? {
            touched.add(room?)?;
        }
    }
    for (key, _) in optional_map(changes, "passages")? {
        let edge = state.get_item("passages")?.get_item(key)?;
        touched.add(edge.get_item("a")?)?;
        touched.add(edge.get_item("b")?)?;
    }
    Ok(rooms)
}

#[pyfunction]
#[pyo3(signature = (previous, state, routes, changes, *, trace=None))]
pub(super) fn spatial_apply<'py>(
    previous: &Obj<'py>,
    state: &Obj<'py>,
    routes: &Dict<'py>,
    changes: &Obj<'py>,
    trace: Option<&Obj<'py>>,
) -> PyResult<Bound<'py, PySet>> {
    let touched = PySet::empty(state.py())?;
    settle(previous, state, routes, changes, trace, &touched)?;
    Ok(touched)
}
