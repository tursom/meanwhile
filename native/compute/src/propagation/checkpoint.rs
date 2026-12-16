//! Private wave boundaries. Digests detect drift; they do not authenticate the caller.
use super::{Layer, Path, Plan, Progress};
use crate::graph::View;
use crate::{check_json, fields, int, name, Result, MAX_BYTES};
use serde_json::{json, Map, Value};
use sha2::{Digest, Sha256};
use std::{collections::BTreeMap, rc::Rc};

fn digest(mut v: Value) -> Result<String> {
    v.sort_all_objects();
    check_json(&v, MAX_BYTES)?;
    Ok(format!("sha256:{:x}", Sha256::digest(v.to_string())))
}

fn binding(input: &Value, view: &View) -> Result<String> {
    let mut graph = input["graph"].clone();
    graph["nodes"] = view
        .nodes
        .iter()
        .map(|(&id, &i)| (id.to_owned(), view.graph[i].clone()))
        .collect();
    graph["edges"] = view
        .edges
        .iter()
        .map(|(&id, &i)| (id.to_owned(), view.graph[i].clone()))
        .collect();
    digest(json!([
        "propagation/1",
        digest(graph)?,
        input["seeds"],
        input["spec"],
        input["revision"]
    ]))
}

fn encode(view: &View, layer: &Layer) -> Result<Value> {
    let mut map = Map::new();
    let mut bytes = 0;
    for ((src, node, path), &signal) in layer {
        let visited: BTreeMap<_, _> = path.iter().map(|&i| (view.id(i), true)).collect();
        let key = json!([view.id(*src), view.id(*node), visited]).to_string();
        bytes += key.len();
        if bytes > MAX_BYTES as usize {
            return Err("checkpoint byte limit".into());
        }
        map.insert(key, json!(signal));
    }
    Ok(Value::Object(map))
}

pub(super) fn save(input: &Value, view: &View, progress: Progress) -> Result<Value> {
    let mut layers = Vec::new();
    let mut bytes = 0;
    for layer in &progress.layers {
        let encoded = encode(view, layer)?;
        bytes += encoded.to_string().len();
        if bytes > MAX_BYTES as usize {
            return Err("checkpoint byte limit".into());
        }
        layers.push(encoded);
    }
    let mut state = json!({"binding":binding(input, view)?, "layers":layers,
        "counters":{"edge_scans":progress.scans, "steps":progress.steps}});
    state["digest"] = json!(digest(state.clone())?);
    Ok(json!({"complete":false, "truncated":false, "state":state}))
}

fn decode(input: &Value, view: &View, row: &Value, scale: i64) -> Result<Layer> {
    let mut layer = Layer::new();
    let resolve = |id: &str| view.nodes.get(id).copied().ok_or("unknown checkpoint node");
    for (key, signal) in row.as_object().ok_or("invalid layer")? {
        let label: Value = serde_json::from_str(key).map_err(|_| "invalid checkpoint label")?;
        let src = name(&label[0])?;
        if input["seeds"].get(src).is_none() {
            return Err("unknown checkpoint seed".into());
        }
        let src = resolve(src)?;
        let node = resolve(name(&label[1])?)?;
        let path: Path = label[2]
            .as_object()
            .ok_or("invalid path")?
            .keys()
            .map(|k| resolve(k))
            .collect::<std::result::Result<_, _>>()?;
        if !path.contains(&src) || !path.contains(&node) {
            return Err("invalid path".into());
        }
        layer.insert((src, node, Rc::new(path)), int(signal, 0, scale)?);
    }
    if layer.is_empty() || &encode(view, &layer)? != row {
        return Err("noncanonical layer".into());
    }
    Ok(layer)
}

pub(super) fn restore(
    input: &Value,
    view: &View,
    plan: &Plan,
    state: &Value,
    initial: &Layer,
) -> Result<Progress> {
    fields(state, "binding layers counters digest")?;
    let saved =
        json!({"binding":state["binding"], "layers":state["layers"], "counters":state["counters"]});
    if state["binding"] != binding(input, view)? || state["digest"] != digest(saved)? {
        return Err("stale or corrupt checkpoint".into());
    }
    let rows = state["layers"]
        .as_array()
        .ok_or("invalid checkpoint layers")?;
    if !(2..=plan.hops).contains(&(rows.len() as i64)) {
        return Err("invalid checkpoint depth".into());
    }
    let layers: Vec<_> = rows
        .iter()
        .map(|r| decode(input, view, r, plan.scale))
        .collect::<Result<_>>()?;
    if &layers[0] != initial {
        return Err("invalid checkpoint seeds".into());
    }
    let c = &state["counters"];
    fields(c, "edge_scans steps")?;
    let scans = int(&c["edge_scans"], 0, plan.scans)?;
    Ok(Progress {
        layers,
        scans,
        steps: int(&c["steps"], scans, plan.steps)?,
    })
}
