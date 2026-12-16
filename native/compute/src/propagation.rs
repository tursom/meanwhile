mod checkpoint;
mod plan;

use crate::graph::View;
use crate::{check_json, flag, int, Result};
use num_bigint::BigUint;
use petgraph::stable_graph::NodeIndex as Node;
use plan::Plan;
use serde_json::Value;
use std::collections::{BTreeMap, BTreeSet};
use std::rc::Rc;

type Arcs = BTreeMap<Node, Vec<(Node, u128)>>;
type Values = BTreeMap<Node, i64>;
type Path = BTreeSet<Node>;
type Layer = BTreeMap<(Node, Node, Rc<Path>), i64>;
type History = BTreeMap<(Node, Node), Vec<(Rc<Path>, i64)>>;

struct Progress {
    layers: Vec<Layer>,
    scans: i64,
    steps: i64,
}

// Round once at the end of the hop. Full int64 scales can need 252 bits.
fn transfer(signal: i64, factor: u128, scale: i64, decay: Option<i64>) -> i64 {
    let scale = scale as u128;
    let signal = signal as u128;
    if decay.is_none() {
        if let Some(n) = signal.checked_mul(factor) {
            return (n / (scale * scale)) as i64;
        }
    }
    let mut n = BigUint::from(signal) * factor;
    let mut d = BigUint::from(scale * scale);
    if let Some(decay) = decay {
        n *= decay as u128;
        d *= scale;
    }
    i64::try_from(n / d).expect("non-amplifying transfer")
}

fn expand(
    layer: &Layer,
    history: &History,
    arcs: &Arcs,
    plan: &Plan,
    scans: &mut i64,
    steps: &mut i64,
) -> Result<Layer> {
    let outgoing = |node: &Node| arcs.get(node).map_or(&[][..], Vec::as_slice);
    // Reserve the complete wave before pruning. Even skipped arcs pay for subset checks.
    let wave = layer
        .keys()
        .map(|(_, n, _)| outgoing(n).len() as i64)
        .sum::<i64>();
    *scans += wave;
    if *scans > plan.scans {
        return Err("max_edge_scans".into());
    }
    *steps += wave;
    for (src, n, path) in layer.keys() {
        for &(dest, _) in outgoing(n) {
            let prior = history.get(&(*src, dest)).map_or(0, Vec::len);
            *steps += (path.len() as i64 + 1) * (prior as i64 + 1);
            if *steps > plan.steps {
                return Err("max_steps exceeded".into());
            }
        }
    }

    let mut next = Layer::new();
    for ((src, n, path), &signal) in layer {
        for &(dest, factor) in outgoing(n) {
            let revisit = path.contains(&dest);
            if revisit && plan.decay.is_none() {
                continue;
            }
            let arrival = transfer(
                signal,
                factor,
                plan.scale,
                if revisit { plan.decay } else { None },
            );
            if arrival < plan.floor {
                continue;
            }
            let mut visited = path.as_ref().clone();
            visited.insert(dest);
            // Only strictly earlier layers of the same source can dominate this suffix.
            if let Some(older) = history.get(&(*src, dest)) {
                if older
                    .iter()
                    .any(|(seen, value)| *value >= arrival && seen.is_subset(&visited))
                {
                    continue;
                }
            }
            let best = next.entry((*src, dest, Rc::new(visited))).or_default();
            *best = (*best).max(arrival);
            if next.len() as i64 > plan.frontier {
                return Err("max_frontier_size".into());
            }
        }
    }
    Ok(next)
}

fn evaluate(input: &Value, view: &View, plan: &Plan, arcs: &Arcs) -> Result<Value> {
    let batch = input
        .get("batch_hops")
        .map(|v| int(v, 1, i64::MAX))
        .transpose()?;
    let mut initial = Layer::new();
    for (id, value) in input["seeds"].as_object().ok_or("expected seeds")? {
        let &node = view.nodes.get(id.as_str()).ok_or("unknown seed")?;
        if !flag(&view.graph[node]["attrs"], "valid", true)? {
            return Err("invalid seed".into());
        }
        let signal = int(value, 0, plan.scale)?;
        if signal >= plan.floor {
            initial.insert((node, node, Rc::new(Path::from([node]))), signal);
        }
    }
    let mut progress = if let Some(state) = input.get("state") {
        checkpoint::restore(input, view, plan, state, &initial)?
    } else {
        Progress {
            scans: 0,
            steps: initial.len() as i64,
            layers: vec![initial],
        }
    };
    if progress.steps > plan.steps {
        return Err("max_steps exceeded".into());
    }
    let start = progress.layers.len() - 1;
    let mut values = Values::new();
    let mut history = History::new();
    let mut labels = 0;
    let mut depth = 0;
    while let Some(layer) = progress.layers.get(depth) {
        labels += layer.len() as i64;
        if labels > plan.labels {
            return Err("max_labels".into());
        }
        if layer.len() as i64 > plan.frontier {
            return Err("max_frontier_size".into());
        }
        for ((src, node, path), &signal) in layer {
            history
                .entry((*src, *node))
                .or_default()
                .push((Rc::clone(path), signal));
            let best = values.entry(*node).or_default();
            *best = (*best).max(signal);
        }
        if values.len() as i64 > plan.visited {
            return Err("max_visited_nodes".into());
        }
        if depth >= start
            && (depth as i64) < plan.hops
            && layer.keys().any(|(_, n, _)| arcs.contains_key(n))
        {
            if batch == Some((depth - start) as i64) {
                return checkpoint::save(input, view, progress);
            }
            let next = expand(
                layer,
                &history,
                arcs,
                plan,
                &mut progress.scans,
                &mut progress.steps,
            )?;
            if !next.is_empty() {
                progress.layers.push(next);
            }
        }
        depth += 1;
    }
    plan.output(view, values)
}

pub fn run(input: &Value, view: &View) -> Result<Value> {
    let plan = Plan::parse(&input["spec"])?;
    let arcs = plan::arcs(view, &input["spec"], plan.scale)?;
    let result = evaluate(input, view, &plan, &arcs)?;
    check_json(&result, plan.bytes)?;
    Ok(result)
}
