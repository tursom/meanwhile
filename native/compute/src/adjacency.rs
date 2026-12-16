use crate::graph::{identity, Types, View};
use crate::{check_json, fields, flag, int, limit, name, Result, MAX_BYTES, MAX_SCANS};
use num_bigint::BigInt;
use petgraph::{
    visit::EdgeRef,
    Direction::{Incoming, Outgoing},
};
use serde_json::{json, Value};
use std::collections::BTreeMap;

pub fn run(input: &Value, view: &View) -> Result<Value> {
    fields(input, "op graph expected_scope node spec diagnostic")?;
    let empty = json!({});
    let spec = input.get("spec").unwrap_or(&empty);
    let reducer = if input["op"] == "aggregate" {
        fields(
            spec,
            "direction allowed_types neighbor_flag max_edge_scans max_bytes reducer field",
        )?;
        name(&spec["reducer"])?
    } else {
        fields(
            spec,
            "direction allowed_types neighbor_flag max_edge_scans max_bytes",
        )?;
        "neighbors"
    };
    let field = match reducer {
        "sum" | "weighted_sum" => Some(name(&spec["field"])?),
        "neighbors" if input["op"] == "neighbors" => None,
        "count" | "exists" if spec.get("field").is_none() => None,
        _ => return Err("invalid reducer or field".into()),
    };
    let direction = spec
        .get("direction")
        .map(name)
        .transpose()?
        .unwrap_or("out");
    let dirs = match direction {
        "out" => &[Outgoing][..],
        "in" => &[Incoming][..],
        "both" => &[Incoming, Outgoing][..],
        _ => return Err("invalid direction".into()),
    };
    let types = Types::parse(spec)?;
    let predicate = spec.get("neighbor_flag").map(name).transpose()?;
    let scans = limit(spec, "max_edge_scans", MAX_SCANS)? as usize;
    let bytes = limit(spec, "max_bytes", MAX_BYTES)?;
    let node = view.resolve(&input["node"])?;
    if !flag(&view.graph[node]["attrs"], "valid", true)? {
        return Err("invalid node".into());
    }

    // A self-loop is a single relation even when looking in both directions.
    let mut candidates = BTreeMap::new();
    for &dir in dirs {
        for edge in view.graph.edges_directed(node, dir) {
            let other = if dir == Outgoing {
                edge.target()
            } else {
                edge.source()
            };
            candidates.insert(name(&edge.weight()["id"])?, (edge.id(), other));
            if candidates.len() > scans {
                return Err("max_edge_scans".into());
            }
        }
    }
    let mut nodes = BTreeMap::from([(view.id(node), identity(view.graph[node]))]);
    let mut edges = Vec::new();
    let mut rows = Vec::new();
    let mut count = 0;
    let mut sum = BigInt::from(0);
    for (idx, other) in candidates.into_values() {
        let edge = view.graph[idx];
        let neighbor = view.graph[other];
        edges.push(identity(edge));
        nodes
            .entry(view.id(other))
            .or_insert_with(|| identity(neighbor));
        let (a, b) = (&edge["attrs"], &neighbor["attrs"]);
        if !types.accepts(edge)
            || !flag(a, "valid", true)?
            || !flag(a, "enabled", true)?
            || !flag(b, "valid", true)?
        {
            continue;
        }
        if let Some(key) = predicate {
            if !b[key].as_bool().ok_or("missing or invalid neighbor flag")? {
                continue;
            }
        }
        count += 1;
        if let Some(key) = field {
            let v = int(&b[key], i64::MIN, i64::MAX)?;
            let weight = if reducer == "weighted_sum" {
                int(&a["weight"], i64::MIN, i64::MAX)?
            } else {
                1
            };
            sum += BigInt::from(v) * weight;
        } else if reducer == "neighbors" {
            rows.push(json!({"edge":identity(edge), "node":identity(neighbor)}));
        }
    }
    let mut result = json!({"complete":true, "truncated":false, "edge_scans":edges.len(),
        "dependencies":{"scope":input["graph"]["scope"], "node":input["node"], "direction":direction,
                        "nodes":nodes.into_values().collect::<Vec<_>>(), "edges":edges}});
    match reducer {
        "neighbors" => result["neighbors"] = Value::Array(rows),
        "count" => result["value"] = json!(count),
        "exists" => result["value"] = json!(count != 0),
        _ => result["value"] = json!(i64::try_from(sum).map_err(|_| "sum overflow")?),
    }
    check_json(&result, bytes)?;
    Ok(result)
}
