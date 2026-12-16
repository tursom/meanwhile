//! Dynamic queries and mutations of the host's validated branch-local graph.
//! Only the routing columns cross the boundary for queries, never object properties.
use serde_json::{json, Value as V};
use std::collections::{BTreeSet, HashMap};

mod edits;
mod search;

type Output = Result<V, String>;

pub fn run(input: &V) -> Result<V, String> {
    match text(&input["op"])? {
        "apply" => edits::apply(input),
        "settle" => edits::settle(input),
        "intervals" => intervals(input),
        "projection" => projection(&input["projections"], text(&input["name"])?),
        "links" | "neighbors" | "search" | "path" | "effects" | "integrate" => search::run(input),
        _ => Err("未知世界图操作".into()),
    }
}

fn text(v: &V) -> Result<&str, String> {
    v.as_str().ok_or_else(|| "图字段需要字符串".into())
}

fn rows(v: &V) -> Result<&[V], String> {
    v.as_array()
        .map(Vec::as_slice)
        .ok_or_else(|| "图字段需要数组".into())
}

fn number(v: &V) -> Result<u64, String> {
    v.as_u64().ok_or_else(|| "图字段需要非负整数".into())
}

fn intervals(i: &V) -> Output {
    let mut start = number(&i["start"])?;
    let stop = start
        .checked_add(number(&i["minutes"])?)
        .ok_or("生命周期时钟无效")?;
    let mut cuts = BTreeSet::from([stop]);
    for pair in rows(&i["records"])? {
        let deadline = crate::life::run(&json!({
            "op":"deadline", "life":pair[0], "stamp":pair[1], "unit":"minute"
        }))?;
        if let Some(end) = deadline.as_u64() {
            if start < end && end < stop {
                cuts.insert(end);
            }
        }
    }
    let mut slices = Vec::with_capacity(cuts.len());
    for end in cuts {
        slices.push((start, end - start));
        start = end;
    }
    Ok(json!(slices))
}

fn projection(projections: &V, name: &str) -> Output {
    match name {
        "movement" | "sound" | "smell" => Ok(json!({
            "edges":["core.Passage"], "direction":"forward", "passage":name, "min_intensity":0.05
        })),
        _ => projections
            .get(name)
            .cloned()
            .ok_or_else(|| format!("未知投影：{name}")),
    }
}

struct Arc<'a> {
    source: &'a str,
    target: &'a str,
    attrs: &'a V,
    kind: &'a str,
    enabled: bool,
    door: &'a V,
}

struct Graph<'a> {
    types: &'a V,
    projections: &'a V,
    arcs: Vec<Arc<'a>>,
    outgoing: HashMap<&'a str, Vec<usize>>,
    incoming: HashMap<&'a str, Vec<usize>>,
}

struct Link<'a> {
    dest: &'a str,
    arc: &'a Arc<'a>,
    cost: u64,
    factor: f64,
}

impl<'a> Graph<'a> {
    fn read(input: &'a V) -> Result<Self, String> {
        let mut graph = Self {
            types: &input["types"],
            projections: &input["projections"],
            arcs: Vec::new(),
            outgoing: HashMap::new(),
            incoming: HashMap::new(),
        };
        for row in rows(&input["arcs"])? {
            let source = text(&row[0])?;
            let target = text(&row[1])?;
            let attrs = &row[2];
            let kind = text(&attrs["type"])?;
            let door = if kind == "core.Passage" {
                &input["doors"][text(&attrs["id"])?]
            } else {
                &V::Null
            };
            graph
                .outgoing
                .entry(source)
                .or_default()
                .push(graph.arcs.len());
            graph.arcs.push(Arc {
                source,
                target,
                attrs,
                kind,
                enabled: row[3] != false,
                door,
            });
        }
        // Predecessor insertion order is independent of successor insertion order.
        for index in rows(&input["incoming"])? {
            let index = usize::try_from(number(index)?).map_err(|_| "无效入边")?;
            let arc = graph.arcs.get(index).ok_or("无效入边")?;
            graph.incoming.entry(arc.target).or_default().push(index);
        }
        Ok(graph)
    }

    fn require(&self, node: &str) -> Result<(), String> {
        self.types
            .get(node)
            .map(|_| ())
            .ok_or_else(|| format!("未知实体：{node}"))
    }

    fn links<'g>(
        &'g self,
        source: &str,
        spec: &V,
        incoming: bool,
        mut visit: impl FnMut(Link<'g>),
    ) -> Result<(), String> {
        let direction = spec["direction"].as_str().unwrap_or("forward");
        let both = direction == "both";
        for reverse in [false, true] {
            if !both && reverse != ((direction == "reverse") != incoming) {
                continue;
            }
            let table = if reverse {
                &self.incoming
            } else {
                &self.outgoing
            };
            for &idx in table.get(source).into_iter().flatten() {
                let arc = &self.arcs[idx];
                let dest = if reverse { arc.source } else { arc.target };
                let mut cost = arc.attrs["cost"].as_u64().unwrap_or(1);
                let mut factor = arc.attrs["transmittance"].as_f64().unwrap_or(1.0);
                if !spec.is_null() {
                    if !arc.enabled || !rows(&spec["edges"])?.iter().any(|kind| kind == arc.kind) {
                        continue;
                    }
                    if arc.kind == "core.Passage" {
                        let sense = text(&spec["passage"])?;
                        let closed = arc.door["door"] != "open";
                        if (both && reverse) || (closed && sense != "sound") {
                            continue;
                        }
                        cost = if closed { 2 } else { 1 };
                        factor = arc.door[format!("{sense}_transmission")]
                            .as_f64()
                            .unwrap_or(if sense == "movement" {
                                1.0
                            } else if closed {
                                0.35
                            } else {
                                0.8
                            });
                    }
                }
                if cost == 0 || !(0.0..=1.0).contains(&factor) {
                    return Err("无效图权重".into());
                }
                visit(Link {
                    dest,
                    arc,
                    cost,
                    factor,
                });
            }
        }
        Ok(())
    }
}
