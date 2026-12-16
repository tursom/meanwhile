use super::{Arcs, Values};
use crate::graph::{Types, View};
use crate::{fields, flag, int, limit, name, names, Result, MAX_BYTES, MAX_SCANS};
use serde_json::{json, Value};
use std::{cmp::Reverse, collections::BTreeMap};

pub struct Plan<'a> {
    pub scale: i64,
    pub floor: i64,
    pub decay: Option<i64>,
    pub hops: i64,
    pub visited: i64,
    pub frontier: i64,
    pub labels: i64,
    pub scans: i64,
    pub steps: i64,
    pub bytes: i64,
    ranking: Option<Ranking<'a>>,
}

struct Ranking<'a> {
    k: usize,
    features: Vec<&'a str>,
    priority: Option<&'a str>,
    remaining: bool,
}

fn require(v: &Value, key: &str, expected: &str) -> Result<()> {
    if v.get(key).is_some() && v[key] != expected {
        return Err(format!("unsupported {key}"));
    }
    Ok(())
}

impl<'a> Plan<'a> {
    pub fn parse(spec: &'a Value) -> Result<Self> {
        fields(spec, "id seed_mode edge_filter transfer frontier output")?;
        require(spec, "seed_mode", "weighted_sources")?;
        let t = &spec["transfer"];
        fields(
            t,
            "scale factors rounding noise_floor cycle_policy revisit_decay",
        )?;
        require(t, "rounding", "floor")?;
        let scale = int(&t["scale"], 1, i64::MAX)?;
        let decay = match t
            .get("cycle_policy")
            .map(name)
            .transpose()?
            .unwrap_or("simple_path")
        {
            "simple_path" if t.get("revisit_decay").is_none() => None,
            "damped_visit" => Some(int(&t["revisit_decay"], 0, scale - 1)?),
            _ => return Err("invalid cycle policy or decay".into()),
        };
        let f = &spec["frontier"];
        fields(f, "max_hops max_visited_nodes dominance_rule max_frontier_size max_labels max_steps max_bytes max_edge_scans")?;
        require(f, "dominance_rule", "pareto_signal_over_hops")?;
        let ranking = if let Some(o) = spec.get("output") {
            require(o, "aggregation", "max_branch")?;
            if let Some(k) = o.get("top_k") {
                fields(
                    o,
                    "aggregation top_k priority_field features tie_breaker include_remaining",
                )?;
                match o.get("tie_breaker").map(name).transpose()? {
                    None | Some("canonical_local_order" | "permitted_features") => (),
                    _ => return Err("unsupported tie breaker".into()),
                }
                Some(Ranking {
                    k: int(k, 1, 4096)? as usize,
                    features: o
                        .get("features")
                        .map(names)
                        .transpose()?
                        .unwrap_or_default(),
                    priority: o.get("priority_field").map(name).transpose()?,
                    remaining: flag(o, "include_remaining", false)?,
                })
            } else {
                fields(o, "aggregation")?;
                None
            }
        } else {
            None
        };
        Ok(Self {
            scale,
            decay,
            ranking,
            floor: t.get("noise_floor").map_or(Ok(0), |v| int(v, 0, scale))?,
            hops: int(&f["max_hops"], 1, i64::MAX)?,
            visited: int(&f["max_visited_nodes"], 1, i64::MAX)?,
            frontier: limit(f, "max_frontier_size", 4096)?,
            labels: limit(f, "max_labels", 8192)?,
            steps: limit(f, "max_steps", 1_000_000)?,
            scans: limit(f, "max_edge_scans", MAX_SCANS)?,
            bytes: limit(f, "max_bytes", MAX_BYTES)?,
        })
    }

    pub fn output(&self, view: &View, values: Values) -> Result<Value> {
        let mut result = json!({"complete":true, "truncated":false});
        let Some(rank) = &self.ranking else {
            result["values"] = json!(values
                .into_iter()
                .map(|(i, v)| (view.id(i), v))
                .collect::<BTreeMap<_, _>>());
            return Ok(result);
        };
        // Ordering includes only the permitted tuple; identical candidates form one class.
        let mut classes = BTreeMap::new();
        for (&idx, &score) in &values {
            let attrs = &view.graph[idx]["attrs"];
            let priority = match rank.priority {
                Some(key) => int(&attrs[key], i64::MIN, i64::MAX)?,
                None => 0,
            };
            let features: Vec<_> = rank.features.iter().map(|&key| &attrs[key]).collect();
            if features
                .iter()
                .any(|v| !(v.is_i64() || v.is_boolean() || v.is_string()))
            {
                return Err("invalid ranking feature".into());
            }
            let key = (
                Reverse(score),
                Reverse(priority),
                json!(features).to_string(),
            );
            classes.entry(key).or_insert((features, 0usize)).1 += 1;
        }
        let mut selected = Vec::new();
        let mut k = rank.k;
        for ((Reverse(score), Reverse(priority), _), (features, n)) in classes {
            let count = n.min(k);
            selected.push(
                json!({"score":score, "priority":priority, "features":features, "count":count}),
            );
            k -= count;
            if k == 0 {
                break;
            }
        }
        result["top_k"] = json!({"selected":selected});
        if rank.remaining {
            result["top_k"]["remaining"] = json!(values.len().saturating_sub(rank.k));
        }
        Ok(result)
    }
}

pub fn arcs(view: &View, spec: &Value, scale: i64) -> Result<Arcs> {
    let empty = json!({});
    let filter = spec.get("edge_filter").unwrap_or(&empty);
    fields(filter, "allowed_types require_propagation_enabled")?;
    let types = Types::parse(filter)?;
    let implicit = !flag(filter, "require_propagation_enabled", false)?;
    let factors = spec["transfer"].get("factors");
    let use_node = match factors {
        None => true,
        Some(v) if v == &json!(["edge.weight"]) => false,
        Some(v) if v == &json!(["edge.weight", "node.conductivity"]) => true,
        _ => return Err("unsupported transfer factors".into()),
    };
    let mut arcs = Arcs::new();
    for &idx in view.edges.values() {
        let edge = view.graph[idx];
        if !types.accepts(edge) {
            continue;
        }
        let attrs = &edge["attrs"];
        let enabled = if attrs.get("enabled").is_some() {
            if attrs.get("propagation_enabled").is_some() {
                return Err("ambiguous edge flag".into());
            }
            "enabled"
        } else {
            "propagation_enabled"
        };
        if !flag(attrs, "valid", true)? || !flag(attrs, enabled, implicit)? {
            continue;
        }
        let (a, b) = view.graph.edge_endpoints(idx).expect("live edge");
        if !flag(&view.graph[a]["attrs"], "valid", true)?
            || !flag(&view.graph[b]["attrs"], "valid", true)?
        {
            continue;
        }
        let weight = int(&attrs["weight"], 0, scale)?;
        if attrs
            .get("precision")
            .is_some_and(|v| v.as_i64() != Some(scale))
        {
            return Err("edge precision mismatch".into());
        }
        let reverse = flag(attrs, "bidirectional", false)? && a != b;
        for (start, end) in [(a, b), (b, a)]
            .into_iter()
            .take(if reverse { 2 } else { 1 })
        {
            if flag(&view.graph[start]["attrs"], "port", false)? {
                continue;
            }
            let target = &view.graph[end]["attrs"];
            let conductivity =
                if use_node && (factors.is_some() || target.get("conductivity").is_some()) {
                    int(&target["conductivity"], 0, scale)?
                } else {
                    scale
                };
            arcs.entry(start)
                .or_default()
                .push((end, weight as u128 * conductivity as u128));
        }
    }
    Ok(arcs)
}
