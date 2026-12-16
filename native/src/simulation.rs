//! Branch-local offstage settlement. The host supplies a read-only snapshot and
//! domain projections. Only the final write set may escape the planner.
use serde_json::{json, Map, Value};
use std::collections::{BTreeMap, BTreeSet};

mod director;
mod events;
#[cfg(test)]
mod tests;
mod window;

type Result<T> = std::result::Result<T, String>;
type Records = Map<String, Value>;
type Adapter<'a> = dyn FnMut(Value) -> Result<Value> + 'a;
const LIMIT: u64 = 1_000_000_000_000_000_000;

fn number(v: &Value, key: &str) -> Result<u64> {
    v[key].as_u64().ok_or_else(|| format!("Invalid {key}"))
}

fn text<'a>(v: &'a Value, key: &str) -> Result<&'a str> {
    v[key].as_str().ok_or_else(|| format!("Invalid {key}"))
}

fn list<'a>(v: &'a Value, key: &str) -> Result<&'a [Value]> {
    match v.get(key) {
        Some(Value::Array(a)) => Ok(a),
        None => Ok(&[]),
        _ => Err(format!("Invalid {key}")),
    }
}

fn object(v: &mut Value) -> Result<&mut Records> {
    v.as_object_mut().ok_or_else(|| "Expected object".into())
}

/// The private snapshot is never enumerated. A null edit is a tombstone,
/// including for keys inserted then consumed within this same turn.
struct Store<'a> {
    base: &'a Value,
    adapter: Option<&'a mut Adapter<'a>>,
    edits: Records,
    child: Option<Records>,
}

impl Store<'_> {
    fn call(&mut self, request: Value) -> Result<Value> {
        let adapter = self
            .adapter
            .as_mut()
            .ok_or_else(|| format!("Domain adapter required: {}", request["op"]))?;
        adapter(request)
    }

    fn get(&mut self, key: &str) -> Result<Value> {
        if let Some(v) = self
            .child
            .as_ref()
            .and_then(|s| s.get(key))
            .or_else(|| self.edits.get(key))
        {
            return Ok(v.clone());
        }
        if self.adapter.is_some() {
            self.call(json!({"op":"get","key":key}))
        } else {
            Ok(self.base[key].clone())
        }
    }

    fn put(&mut self, key: String, value: Value) {
        self.child
            .as_mut()
            .unwrap_or(&mut self.edits)
            .insert(key, value);
    }

    fn scan(&mut self, prefix: &str, upper: &str) -> Result<Records> {
        if self.adapter.is_some() {
            let mut data = self.call(json!({"op":"scan","prefix":prefix,"upper":upper}))?;
            return Ok(std::mem::take(object(&mut data)?));
        }
        Ok(self
            .base
            .as_object()
            .into_iter()
            .flatten()
            .filter(|(k, _)| k.starts_with(prefix) && k.as_str() <= upper)
            .map(|(k, v)| (k.clone(), v.clone()))
            .collect())
    }

    // The domain adapter mirrors just its own indexes on a scratch overlay.
    // It never writes the caller's overlay, even on a successful projection.
    fn project(&mut self, request: Value) -> Result<()> {
        let mut delta = self.call(request)?;
        for (k, v) in std::mem::take(object(&mut delta)?) {
            self.put(k, v);
        }
        Ok(())
    }

    fn begin(&mut self) -> Result<()> {
        if self.adapter.is_some() {
            self.call(json!({"op":"begin"}))?;
        }
        self.child = Some(Records::new());
        Ok(())
    }

    fn finish(&mut self, accept: bool) -> Result<()> {
        if self.adapter.is_some() {
            self.call(json!({"op":"finish","accept":accept}))?;
        }
        let delta = self.child.take().ok_or("Missing simulation transaction")?;
        if accept {
            self.edits.extend(delta);
        }
        Ok(())
    }
}

/// JSON entry for a materialized private index or a model-validated event.
/// Hosted plans use the same dispatcher, with lazy CAS reads and projections.
pub fn run(input: &Value) -> std::result::Result<Value, String> {
    dispatch(input, None)
}

fn dispatch<'a>(input: &'a Value, adapter: Option<&'a mut Adapter<'a>>) -> Result<Value> {
    let mut store = Store {
        base: &input["private"],
        adapter,
        edits: Records::new(),
        child: None,
    };
    let mut result = match input["op"].as_str().unwrap_or("plan") {
        "plan" => window::plan(&mut store, input)?,
        "beat" => director::step(&mut store, input)?,
        "watch" => {
            store.refresh(&input["nodes"], number(input, "minute")?)?;
            json!({})
        }
        "observe" => {
            let c = &input["candidate"];
            let mut window = input["previous"].clone();
            window::observe(
                &mut window,
                text(c, "candidate_id")?,
                number(input, "minute")?,
                c["total_score"].as_f64().ok_or("Invalid score")?,
                c["requires_player_decision"] == true,
            );
            json!({"window":window})
        }
        "merge" => json!({"added":store.merge(&input["event"])?}),
        "register" => {
            store.register(input["candidate"].clone(), number(input, "minute")?)?;
            json!({})
        }
        _ => return Err("Unknown simulation operation".into()),
    };
    result["edits"] = Value::Object(store.edits);
    Ok(result)
}

#[cfg(feature = "python")]
pub fn register(m: &pyo3::Bound<'_, pyo3::types::PyModule>) -> pyo3::PyResult<()> {
    use pyo3::{
        exceptions::{PyKeyError, PyTypeError, PyValueError},
        prelude::*,
    };

    #[pyfunction]
    fn simulation_plan(input: &str, adapter: &Bound<'_, PyAny>) -> PyResult<String> {
        let input =
            serde_json::from_str(input).map_err(|e| PyValueError::new_err(format!("{e}")))?;
        let mut failure = None;
        let mut rejection = None;
        let mut call = |request: Value| -> Result<Value> {
            if failure.is_some() {
                return Err("Simulation adapter failed".into());
            }
            rejection = None;
            let response: String = adapter
                .call1((request.to_string(),))
                .and_then(|v| v.extract())
                .map_err(|e| {
                    let py = adapter.py();
                    if e.is_instance_of::<PyValueError>(py)
                        || e.is_instance_of::<PyTypeError>(py)
                        || e.is_instance_of::<PyKeyError>(py)
                    {
                        rejection = Some(e);
                    } else {
                        failure = Some(e);
                    }
                    "Simulation adapter failed".to_owned()
                })?;
            serde_json::from_str(&response).map_err(|e| e.to_string())
        };
        let result = dispatch(&input, Some(&mut call));
        if let Some(e) = failure.or(rejection) {
            return Err(e);
        }
        result.map(|v| v.to_string()).map_err(PyValueError::new_err)
    }
    m.add_function(wrap_pyfunction!(simulation_plan, m)?)
}
