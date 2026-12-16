//! Spatial settlement on the host's private, already staged snapshot.

#![cfg(feature = "python")]

mod clock;
mod items;
mod movement;

use pyo3::{
    exceptions::PyValueError,
    prelude::*,
    types::{PyDict, PyList, PySet, PyString},
};

type Obj<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

fn map<'py>(obj: &Obj<'py>, field: &str) -> PyResult<Dict<'py>> {
    Ok(obj.get_item(field)?.cast_into()?)
}

fn get<'py>(obj: &Obj<'py>, field: &str) -> PyResult<Obj<'py>> {
    Ok(obj
        .cast::<PyDict>()?
        .get_item(field)?
        .unwrap_or_else(|| obj.py().None().into_bound(obj.py())))
}

fn optional_map<'py>(obj: &Obj<'py>, field: &str) -> PyResult<Dict<'py>> {
    let value = get(obj, field)?;
    if value.is_none() {
        Ok(PyDict::new(obj.py()))
    } else {
        Ok(value.cast_into()?)
    }
}

fn position<'py>(people: &Dict<'py>, who: &Obj<'py>) -> PyResult<Obj<'py>> {
    let person = people
        .get_item(who)?
        .ok_or_else(|| PyValueError::new_err(format!("未知人物：{who}")))?;
    match person.cast::<PyDict>()?.get_item("spatial")? {
        None => Ok(people.py().None().into_bound(people.py())),
        Some(s) if s.is_instance_of::<PyDict>() => get(&s, "scene"),
        _ => Err(PyValueError::new_err("spatial 必须是对象")),
    }
}

#[pyfunction]
fn spatial_location<'py>(state: &Obj<'py>) -> PyResult<Obj<'py>> {
    let here = position(
        &map(state, "characters")?,
        &state.get_item("controlled_id")?,
    )?;
    if here.is_none() {
        return Ok(here);
    }
    let rooms = map(state, "scenes")?;
    if !here.is_instance_of::<PyString>() || !rooms.contains(&here)? {
        return Err(PyValueError::new_err(format!("未知场景：{here}")));
    }
    rooms.as_any().get_item(here)?.get_item("name")
}

#[pyfunction]
fn spatial_sync(state: &Obj<'_>) -> PyResult<()> {
    state
        .get_item("world")?
        .set_item("location", spatial_location(state)?)
}

#[pyfunction]
fn spatial_seed(state: &Obj<'_>, layout: &Obj<'_>, default: &Obj<'_>) -> PyResult<()> {
    let py = state.py();
    let (rooms, passages) = if layout.is_none() {
        (PyDict::new(py), PyDict::new(py))
    } else {
        (
            optional_map(layout, "scenes")?,
            optional_map(layout, "passages")?,
        )
    };
    for (_, room) in &rooms {
        room.set_item(
            "last_updated",
            state.get_item("world")?.get_item("elapsed_minutes")?,
        )?;
    }
    state.set_item("scenes", &rooms)?;
    state.set_item("passages", passages)?;
    state.set_item("pending", PyList::empty(py))?;
    if layout.is_none() {
        return spatial_sync(state);
    }
    for (who, person) in map(state, "characters")? {
        if let Some(spatial) = person.cast::<PyDict>()?.get_item("spatial")? {
            if !spatial.is_instance_of::<PyDict>() {
                return Err(PyValueError::new_err(format!(
                    "{who} 的 spatial 必须是对象"
                )));
            }
            let here = spatial.call_method1("setdefault", ("scene", default))?;
            if !here.is_instance_of::<PyString>() || !rooms.contains(&here)? {
                return Err(PyValueError::new_err(format!(
                    "{who} 缺少有效初始场景：{here}"
                )));
            }
        }
    }
    spatial_sync(state)?;
    let holders = items::spatial_owners(state)?;
    for (key, item) in map(state, "items")? {
        if !holders.contains(&key)? && !item.contains("location")? {
            if default.is_none() {
                return Err(PyValueError::new_err(format!("{key} 缺少初始位置")));
            }
            let loc = PyDict::new(py);
            loc.set_item("relation", "at")?;
            loc.set_item("scene", default)?;
            item.set_item("location", loc)?;
        }
    }
    Ok(())
}

#[cfg(feature = "python")]
pub fn register(m: &pyo3::Bound<'_, pyo3::types::PyModule>) -> pyo3::PyResult<()> {
    m.add_function(wrap_pyfunction!(clock::spatial_assign, m)?)?;
    m.add_function(wrap_pyfunction!(clock::spatial_task, m)?)?;
    m.add_function(wrap_pyfunction!(clock::spatial_schedule, m)?)?;
    m.add_function(wrap_pyfunction!(clock::spatial_finish, m)?)?;
    m.add_function(wrap_pyfunction!(spatial_seed, m)?)?;
    m.add_function(wrap_pyfunction!(items::spatial_owners, m)?)?;
    m.add_function(wrap_pyfunction!(items::spatial_item_rooms, m)?)?;
    m.add_function(wrap_pyfunction!(items::spatial_relocate, m)?)?;
    m.add_function(wrap_pyfunction!(movement::spatial_graph, m)?)?;
    m.add_function(wrap_pyfunction!(movement::spatial_move, m)?)?;
    m.add_function(wrap_pyfunction!(movement::spatial_apply, m)?)?;
    m.add_function(wrap_pyfunction!(spatial_location, m)?)?;
    m.add_function(wrap_pyfunction!(spatial_sync, m)?)
}
