use super::quantities::{advance, number, BLADDER, RESERVOIR};
use pyo3::{
    exceptions::PyValueError,
    prelude::*,
    types::{PyDict, PySet},
};

type Dict<'py> = Bound<'py, PyDict>;

fn child<'py>(parent: &Dict<'py>, key: &str) -> PyResult<Dict<'py>> {
    if let Some(value) = parent.get_item(key)? {
        return Ok(value.cast_into::<PyDict>()?);
    }
    let value = PyDict::new(parent.py());
    parent.set_item(key, &value)?;
    Ok(value)
}

#[pyfunction]
pub fn standard_physiology<'py>(
    components: &Dict<'py>,
    minutes: &Bound<'py, PyAny>,
) -> PyResult<Dict<'py>> {
    let edits = PyDict::new(components.py());
    let minutes = number(minutes)?;
    let mut owners: Vec<String> = components.keys().extract()?;
    owners.sort_unstable();
    for owner in owners {
        let attached = components
            .as_any()
            .get_item(&owner)?
            .cast_into::<PyDict>()?;
        for key in [RESERVOIR, BLADDER] {
            if let Some(row) = attached.get_item(key)?.filter(|v| !v.is_none()) {
                let patch = advance(&row, key, &minutes)?;
                if !patch.is_empty() {
                    child(&edits, &owner)?.set_item(key, patch)?;
                }
            }
        }
    }
    Ok(edits)
}

// Consume handlers lazily so duplicate writes fail before the next handler runs.
#[pyfunction]
pub fn standard_time_edits<'py>(
    batches: &Bound<'py, PyAny>,
    effects: &Bound<'py, PyAny>,
) -> PyResult<(Dict<'py>, Bound<'py, PySet>)> {
    let py = batches.py();
    let edits = PyDict::new(py);
    let writes = PySet::empty(py)?;
    for batch in batches.try_iter()? {
        for (owner, components) in batch?.cast::<PyDict>()? {
            let owner: String = owner.extract()?;
            for (key, patch) in components.cast::<PyDict>()? {
                let key: String = key.extract()?;
                let target = child(&child(&edits, &owner)?, &key)?;
                let mut overlap = Vec::<String>::new();
                for (alias, value) in patch.cast::<PyDict>()? {
                    let alias: String = alias.extract()?;
                    if target.contains(&alias)? {
                        overlap.push(alias);
                    } else {
                        target.set_item(&alias, value)?;
                        writes.add((&owner, format!("{key}.{alias}")))?;
                    }
                }
                if !overlap.is_empty() {
                    overlap.sort_unstable();
                    let fields = overlap.into_pyobject(py)?.repr()?;
                    return Err(PyValueError::new_err(format!(
                        "标准库时间结算字段重复：{owner} {key}.{fields}"
                    )));
                }
            }
        }
    }
    if !edits.is_empty() {
        let mut conflict: Option<(String, String)> = None;
        for effect in effects.try_iter()? {
            let row = effect?;
            let claim = (row.get_item("actor")?, row.get_item("field")?);
            if writes.contains((&claim.0, &claim.1))? {
                let pair = (claim.0.extract()?, claim.1.extract()?);
                if conflict.as_ref().is_none_or(|first| pair < *first) {
                    conflict = Some(pair);
                }
            }
        }
        if let Some((owner, field)) = conflict {
            return Err(PyValueError::new_err(format!(
                "标准库时间结算与规则包重复写入：{owner}.{field}"
            )));
        }
    }
    Ok((edits, writes))
}
