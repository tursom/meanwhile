//! D28 benchmark bridge only. Keep the production scalar evaluator as oracle.
use pyo3::{exceptions::PyValueError, prelude::*};
use serde_json::Value;

fn evaluate(input: &str) -> Result<String, String> {
    let mut request: Value = serde_json::from_str(input).map_err(|e| e.to_string())?;
    let Some(Value::Array(rows)) = request.as_object_mut().and_then(|obj| obj.remove("rows"))
    else {
        return Err("invalid batch".into());
    };
    if rows.is_empty() || rows.len() > 64 {
        return Err("invalid batch size".into());
    }
    request["op"] = "retention".into();
    let mut output = Vec::with_capacity(rows.len());
    for row in rows {
        request["record"] = row;
        output.push(meanwhile_native::cognition::run(&request)?);
    }
    Ok(Value::Array(output).to_string())
}

#[pyfunction]
fn batch(py: Python<'_>, input: String) -> PyResult<String> {
    py.detach(move || evaluate(&input))
        .map_err(PyValueError::new_err)
}

#[pymodule]
fn retention_batch(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(batch, m)?)
}
