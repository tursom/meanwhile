use super::{number, projection, rows, text, Graph, Output, V};
use serde_json::json;
use std::cmp::Reverse;
use std::collections::{BTreeMap, BinaryHeap, HashMap, HashSet};

struct Query<'a> {
    name: &'a str,
    source: &'a str,
    reach: u64,
    target_type: Option<&'a str>,
    destination: Option<&'a str>,
    paths: bool,
    excluded: &'a HashSet<&'a str>,
}

struct Hit {
    target: String,
    cost: u64,
    power: f64,
    parent: Option<usize>,
}

#[derive(Default)]
struct Results<'a> {
    hits: Vec<Hit>,
    // Flat label arena: an improved detour must not rewrite an earlier path.
    parents: Vec<(&'a str, Option<usize>)>,
}

fn search<'a>(g: &'a Graph, q: Query<'a>) -> Result<Results<'a>, String> {
    let spec = projection(g.projections, q.name)?;
    let threshold = spec["min_intensity"].as_f64().ok_or("缺少投影阈值")?;
    g.require(q.source)?;
    let mut result = Results::default();
    if q.excluded.contains(q.source) {
        return Ok(result);
    }
    // Positive finite f64 bit patterns sort like their values. Serial breaks
    // ties in adjacency order, independently of hash or entity key ordering.
    let mut serial = 0usize;
    let mut queue = BinaryHeap::from([(
        Reverse(0u64),
        1.0f64.to_bits(),
        Reverse(serial),
        q.source,
        None,
    )]);
    let mut best = HashMap::new();
    let mut edge_ids = HashMap::new();
    let mut edges: Vec<Hit> = Vec::new();
    while let Some((Reverse(cost), bits, _, node, parent)) = queue.pop() {
        let power = f64::from_bits(bits);
        if power <= *best.get(node).unwrap_or(&0.0) {
            continue;
        }
        if best.insert(node, power).is_none()
            && q.target_type
                .is_none_or(|kind| cost > 0 && g.types[node] == kind)
            && q.destination.is_none_or(|dest| dest == node)
        {
            result.hits.push(Hit {
                target: node.into(),
                cost,
                power,
                parent,
            });
            if q.destination.is_some() {
                break;
            }
        }
        if cost >= q.reach {
            continue;
        }
        let parent = q.paths.then(|| {
            result.parents.push((node, parent));
            result.parents.len() - 1
        });
        g.links(node, &spec, false, |link| {
            if q.excluded.contains(link.dest) || link.cost > q.reach - cost {
                return;
            }
            let distance = cost + link.cost;
            let intensity = power * link.factor;
            if intensity < threshold {
                return;
            }
            // Parallel and returning arcs qualify even when their endpoint is settled.
            if q.target_type == Some(link.arc.kind) {
                if let Some(id) = link.arc.attrs["id"].as_str() {
                    let idx = *edge_ids.entry(id).or_insert_with(|| {
                        edges.push(Hit {
                            target: format!("edge:{id}"),
                            cost: distance,
                            power: intensity,
                            parent: None,
                        });
                        edges.len() - 1
                    });
                    let hit = &mut edges[idx];
                    if distance < hit.cost || (distance == hit.cost && intensity > hit.power) {
                        hit.cost = distance;
                        hit.power = intensity;
                    }
                }
            }
            if intensity > *best.get(link.dest).unwrap_or(&0.0) {
                serial += 1;
                queue.push((
                    Reverse(distance),
                    intensity.to_bits(),
                    Reverse(serial),
                    link.dest,
                    parent,
                ));
            }
        })?;
    }
    edges.sort_by_key(|e| (e.cost, Reverse(e.power.to_bits())));
    result.hits.extend(edges);
    Ok(result)
}

fn rules(g: &Graph, i: &V, excluded: &HashSet<&str>, integrate: bool) -> Output {
    let mut effects = Vec::new();
    let mut totals = BTreeMap::new();
    let duration = if integrate {
        // Keep one running total per field, including expired targets and zero
        // totals. Clamp only after the final lifetime interval.
        for row in rows(&i["deltas"])? {
            let key = (text(&row[0])?.to_owned(), text(&row[1])?);
            let delta = text(&row[2])?.parse::<i128>().map_err(|_| "图增量无效")?;
            totals.insert(key, delta);
        }
        number(&i["duration"])?
    } else {
        0
    };
    let filter = if integrate {
        Some("adjust")
    } else {
        i["kind"].as_str()
    };
    let mut rules: Vec<_> = i["rules"].as_object().ok_or("无效图规则")?.iter().collect();
    rules.sort_unstable_by_key(|(name, _)| *name);
    for (key, rule) in rules {
        if filter.is_some_and(|kind| rule["kind"] != kind) {
            continue;
        }
        let reach = number(&rule["reach"])?;
        let results = search(
            g,
            Query {
                name: text(&rule["projection"])?,
                source: text(&rule["source"])?,
                reach,
                target_type: Some(text(&rule["target"])?),
                destination: None,
                paths: false,
                excluded,
            },
        )?;
        for hit in results.hits {
            if integrate {
                let field = text(&rule["field"])?;
                let rate = rule["per_minute"].as_i64().ok_or("无效图速率")?;
                let total = totals.entry((hit.target, field)).or_insert(0i128);
                *total = total
                    .checked_add(i128::from(rate) * i128::from(duration))
                    .ok_or("图增量溢出")?;
            } else {
                let mut effect = json!({"rule":key, "target":hit.target, "cost":hit.cost,
                    "strength":reach - hit.cost + 1, "intensity":hit.power});
                for field in ["kind", "message", "field", "per_minute"] {
                    if let Some(value) = rule.get(field) {
                        effect[field] = value.clone();
                    }
                }
                effects.push(effect);
            }
        }
    }
    if integrate {
        return Ok(V::Array(
            totals
                .into_iter()
                .map(|((target, field), delta)| json!([target, field, delta.to_string()]))
                .collect(),
        ));
    }
    Ok(V::Array(effects))
}

fn links(g: &Graph, source: &str, spec: &V, incoming: bool) -> Output {
    let mut links = Vec::new();
    g.links(source, spec, incoming, |link| {
        let mut attrs = link.arc.attrs.clone();
        if !spec.is_null() && link.arc.kind == "core.Passage" {
            attrs["cost"] = json!(link.cost);
            attrs["transmittance"] = json!(link.factor);
        }
        links.push(json!([link.dest, attrs]));
    })?;
    Ok(V::Array(links))
}

pub(super) fn run(i: &V) -> Output {
    let g = Graph::read(&i["graph"])?;
    let op = text(&i["op"])?;
    if op == "links" {
        return links(&g, text(&i["source"])?, &i["spec"], i["incoming"] == true);
    }
    if op == "neighbors" {
        let source = text(&i["source"])?;
        g.require(source)?;
        let spec = match text(&i["name"])? {
            "all" => V::Null,
            name => projection(g.projections, name)?,
        };
        return Ok(V::Array(vec![
            links(&g, source, &spec, false)?,
            links(&g, source, &spec, true)?,
        ]));
    }
    let excluded: HashSet<_> = i["excluded"]
        .as_array()
        .into_iter()
        .flatten()
        .map(text)
        .collect::<Result<_, _>>()?;
    if matches!(op, "effects" | "integrate") {
        return rules(&g, i, &excluded, op == "integrate");
    }
    let destination = if op == "path" {
        let target = text(&i["target"])?;
        g.require(target)?;
        Some(target)
    } else {
        None
    };
    let results = search(
        &g,
        Query {
            name: text(&i["name"])?,
            source: text(&i["source"])?,
            reach: if i["reach"].is_null() {
                u64::MAX
            } else {
                number(&i["reach"])?
            },
            target_type: i["target_type"].as_str(),
            destination,
            paths: op == "path" || i["paths"] == true,
            excluded: &excluded,
        },
    )?;
    if op == "path" {
        let Some(hit) = results.hits.first() else {
            return Ok(json!({"path":[], "cost":null, "intensity":0.0}));
        };
        let mut path = vec![hit.target.as_str()];
        let mut parent = hit.parent;
        while let Some(index) = parent {
            let (node, prev) = results.parents[index];
            path.push(node);
            parent = prev;
        }
        path.reverse();
        return Ok(json!({"path":path, "cost":hit.cost, "intensity":hit.power}));
    }
    let hits: Vec<_> = results
        .hits
        .into_iter()
        .map(|h| (h.target, h.cost, h.power, h.parent))
        .collect();
    Ok(json!({"hits":hits, "parents":results.parents}))
}
