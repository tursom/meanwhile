#![doc = include_str!("../README.md")]
#![forbid(unsafe_code)]

mod adjacency;
mod graph;
mod propagation;

use serde_json::{json, Value};
use std::collections::BTreeSet;

type Result<T> = std::result::Result<T, String>;
const MAX_BYTES: i64 = 1 << 20;
const MAX_SCANS: i64 = 100_000;

/// The caller binds permissions and logical time. Only complete results are usable.
pub fn query(input: &Value) -> std::result::Result<Value, String> {
    if input["op"] == "propagate" {
        fields(
            input,
            "op graph expected_scope spec seeds diagnostic revision batch_hops state",
        )?;
        // A valid suspension must still fit alongside the original graph on resume.
        for item in input.as_object().ok_or("expected object")?.values() {
            check_json(item, MAX_BYTES)?;
        }
    } else {
        check_json(input, MAX_BYTES)?;
    }
    let diagnostic = flag(input, "diagnostic", false)?;
    let view = graph::View::new(&input["graph"])?;
    if let Some(scope) = input.get("expected_scope") {
        graph::reference(scope)?;
        if scope != &input["graph"]["scope"] {
            return Err("scope mismatch".into());
        }
    }
    let result = match input["op"].as_str() {
        Some("neighbors" | "aggregate") => adjacency::run(input, &view),
        Some("propagate") => propagation::run(input, &view),
        _ => return Err("unsupported graph operation".into()),
    };
    match result {
        Err(e)
            if diagnostic
                && matches!(
                    e.as_str(),
                    "max_edge_scans" | "max_frontier_size" | "max_labels" | "max_visited_nodes"
                ) =>
        {
            Ok(json!({"complete":false, "truncated":true}))
        }
        other => other,
    }
}

// Bound recursion and string volume before serializing, including unused attributes.
fn check_json(value: &Value, max_bytes: i64) -> Result<()> {
    fn visit(v: &Value, depth: usize, nodes: &mut usize, bytes: &mut usize) -> Result<()> {
        *nodes += 1;
        if depth > 48 || *nodes > 65_536 {
            return Err("JSON tree limit".into());
        }
        match v {
            Value::Number(n) if !n.is_i64() => return Err("expected signed 64-bit integer".into()),
            Value::String(s) => *bytes += s.len(),
            Value::Array(a) => {
                for item in a {
                    visit(item, depth + 1, nodes, bytes)?;
                }
            }
            Value::Object(o) => {
                for (k, item) in o {
                    *nodes += 1;
                    *bytes += k.len();
                    visit(item, depth + 1, nodes, bytes)?;
                }
            }
            _ => (),
        }
        if *bytes > MAX_BYTES as usize {
            return Err("JSON byte limit".into());
        }
        Ok(())
    }
    visit(value, 0, &mut 0, &mut 0)?;
    if value.to_string().len() > max_bytes as usize {
        return Err("JSON byte limit".into());
    }
    Ok(())
}

fn fields(v: &Value, allowed: &str) -> Result<()> {
    for key in v.as_object().ok_or("expected object")?.keys() {
        if !allowed.split_ascii_whitespace().any(|k| k == key) {
            return Err("unexpected field".into());
        }
    }
    Ok(())
}

fn name(v: &Value) -> Result<&str> {
    v.as_str()
        .filter(|s| !s.is_empty())
        .ok_or_else(|| "expected nonempty name".into())
}

fn names(v: &Value) -> Result<Vec<&str>> {
    let mut seen = BTreeSet::new();
    v.as_array()
        .ok_or("expected name list")?
        .iter()
        .map(|s| {
            let k = name(s)?;
            if !seen.insert(k) {
                return Err("duplicate name".into());
            }
            Ok(k)
        })
        .collect()
}

fn flag(v: &Value, key: &str, default: bool) -> Result<bool> {
    match v.get(key) {
        Some(x) => x.as_bool().ok_or_else(|| format!("invalid flag: {key}")),
        None => Ok(default),
    }
}

fn int(v: &Value, low: i64, high: i64) -> Result<i64> {
    v.as_i64()
        .filter(|n| (low..=high).contains(n))
        .ok_or_else(|| "integer outside range".into())
}

fn limit(v: &Value, key: &str, max: i64) -> Result<i64> {
    v.get(key).map_or(Ok(max), |x| int(x, 1, max))
}
