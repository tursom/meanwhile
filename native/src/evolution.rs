//! Execution of a closed compiler.evolution.Plan on one authorized projection.
//! No world, clock authority or mutable host state crosses this boundary.

use meanwhile_vm::PlanCache;
use serde::{Deserialize, Serialize};
use serde_json::{json, Map, Value};
use sha2::{Digest, Sha256};
use std::cell::Cell;
use std::collections::{BTreeMap, BTreeSet};

mod settle;
mod writes;

type Result<T> = std::result::Result<T, String>;
type Object = Map<String, Value>;
const LIMIT: i64 = (1 << 53) - 1;
const OVERFLOW: &str = "expected exact integer or integer overflow";

fn int(v: &Value) -> Result<i64> {
    v.as_i64()
        .filter(|n| (-LIMIT..=LIMIT).contains(n))
        .ok_or_else(|| OVERFLOW.into())
}

fn exact(n: i128) -> Result<Value> {
    if n.unsigned_abs() > LIMIT as u128 {
        return Err(OVERFLOW.into());
    }
    Ok(Value::from(n as i64))
}

fn boolean(v: &Value) -> Result<bool> {
    v.as_bool().ok_or_else(|| "expected boolean".into())
}

fn text(v: &Value) -> Result<&str> {
    v.as_str().ok_or_else(|| "expected string".into())
}

fn array(v: &Value) -> Result<&Vec<Value>> {
    v.as_array().ok_or_else(|| "expected array".into())
}

fn object(v: &Value) -> Result<&Object> {
    v.as_object().ok_or_else(|| "expected object".into())
}

fn valid(v: &Value) -> Result<()> {
    match v {
        Value::Number(_) => {
            int(v)?;
        }
        Value::Bool(_) => (),
        Value::String(s) if s.chars().count() <= 256 => (),
        Value::Array(items) => {
            if items.len() > 256
                || !items
                    .iter()
                    .all(|s| s.as_str().is_some_and(|s| s.chars().count() <= 256))
            {
                return Err("invalid set".into());
            }
        }
        _ => return Err("invalid property value".into()),
    }
    Ok(())
}

// Persisted keys and event IDs use Python's compact, ensure_ascii=True JSON.
fn encode(value: &impl Serialize) -> Result<String> {
    use std::fmt::Write;
    let raw = serde_json::to_string(value).map_err(|e| e.to_string())?;
    if raw.bytes().all(|b| b < 127) {
        return Ok(raw);
    }
    let mut out = String::with_capacity(raw.len());
    for unit in raw.encode_utf16() {
        if unit < 127 {
            out.push(unit as u8 as char)
        } else {
            write!(out, "\\u{unit:04x}").unwrap()
        }
    }
    Ok(out)
}

fn digest(value: &impl Serialize) -> Result<String> {
    Ok(hex::encode(Sha256::digest(encode(value)?.as_bytes())))
}

#[derive(Deserialize)]
struct Change {
    key: String,
    op: String,
    value: Value,
    merge: String,
    priority: i64,
    minimum: i64,
    maximum: i64,
    clamp_low: bool,
    clamp_high: bool,
}

#[derive(Deserialize)]
struct Rule {
    id: String,
    alias: String,
    kind: String,
    clock: String,
    trigger: String,
    event: String,
    guard: Value,
    watch: Value,
    transition: String,
    locals: Object,
    outputs: Object,
    changes: Vec<Change>,
    emits: Vec<Value>,
    thresholds: Vec<(String, bool, i64, Value)>,
}

#[derive(Clone, Copy)]
struct Row<'a> {
    source: &'a str,
    target: &'a str,
    edge: &'a str,
}

impl<'a> Row<'a> {
    fn id(self, alias: &str) -> Result<&'a str> {
        match alias {
            "source" => Ok(self.source),
            "target" => Ok(self.target),
            "edge" => Ok(self.edge),
            _ => Err("unknown variable".into()),
        }
    }
}

struct Graph<'a> {
    input: &'a Value,
    nodes: BTreeMap<&'a str, Vec<&'a str>>,
    adj: BTreeMap<(&'a str, &'a str, &'a str), Vec<Row<'a>>>,
    props: BTreeMap<&'a str, Value>,
    providers: BTreeMap<&'a str, &'a Rule>,
    work: Cell<usize>,
}

fn budget(input: &Value, name: &str, max: usize) -> usize {
    input["limits"][name]
        .as_u64()
        .map_or(max, |n| n.min(max as u64) as usize)
}

impl<'a> Graph<'a> {
    fn new(input: &'a Value, rules: &'a [Rule]) -> Result<Self> {
        let mut graph = Self {
            input,
            nodes: BTreeMap::new(),
            adj: BTreeMap::new(),
            props: BTreeMap::new(),
            providers: BTreeMap::new(),
            work: Cell::new(budget(input, "work", 1_000_000)),
        };
        let nodes = object(&input["nodes"])?;
        let edges = object(&input["edges"])?;
        if nodes.len() > 4096 || edges.len() > 16384 || rules.len() > 256 {
            return Err("graph budget exceeded".into());
        }
        for (id, node) in nodes {
            graph
                .nodes
                .entry(text(&node["type"])?)
                .or_default()
                .push(id);
            object(&node["properties"])?;
            graph.props.insert(id, node["properties"].clone());
        }
        for (edge, item) in edges {
            let source = text(&item["source"])?;
            let target = text(&item["target"])?;
            let kind = text(&item["type"])?;
            if !nodes.contains_key(source) || !nodes.contains_key(target) {
                return Err("unknown endpoint".into());
            }
            let row = Row {
                source,
                target,
                edge,
            };
            graph
                .adj
                .entry((source, "outgoing", kind))
                .or_default()
                .push(row);
            graph
                .adj
                .entry((target, "incoming", kind))
                .or_default()
                .push(row);
        }
        for rule in rules {
            for slot in rule.outputs.keys() {
                graph.providers.insert(slot, rule);
            }
        }
        Ok(graph)
    }

    fn spend(&self, n: usize) -> Result<()> {
        self.work.set(
            self.work
                .get()
                .checked_sub(n)
                .ok_or("work budget exceeded")?,
        );
        Ok(())
    }

    fn generation(&self, node: &str) -> &'a Value {
        &self.input["nodes"][node]["generation"]
    }

    fn nodes_of(&self, rule: &Rule) -> &[&'a str] {
        self.nodes
            .get(rule.kind.as_str())
            .map_or(&[], Vec::as_slice)
    }

    fn provider(&self, slot: &str) -> Result<&'a Rule> {
        self.providers
            .get(slot)
            .copied()
            .ok_or_else(|| format!("missing provider {slot}"))
    }

    fn derived(&self, cache: &mut Cache, slot: &str, node: &str, depth: usize) -> Result<Value> {
        if let Some(v) = cache.values.get(slot).and_then(|m| m.get(node)) {
            return Ok(v.clone());
        }
        let r = self.provider(slot)?;
        if self.input["nodes"][node]["type"] != r.kind {
            return Err(format!("incompatible slot {slot}"));
        }
        let v = Frame::new(self, cache, r, node).eval(&r.outputs[slot], None, depth)?;
        cache
            .values
            .entry(slot.into())
            .or_default()
            .insert(node.into(), v.clone());
        Ok(v)
    }

    fn derive(&self) -> Result<Value> {
        let mut cache = Cache::default();
        let mut out = json!({});
        for name in array(&self.input["order"])? {
            let slot = text(name)?;
            for &node in self.nodes_of(self.provider(slot)?) {
                out[node][slot] = self.derived(&mut cache, slot, node, 0)?;
            }
        }
        Ok(out)
    }
}

#[derive(Default)]
struct Cache {
    values: BTreeMap<String, Object>,
    vm: PlanCache,
}

struct Frame<'s, 'a> {
    graph: &'s Graph<'a>,
    cache: &'s mut Cache,
    rule: &'s Rule,
    node: &'s str,
    locals: Object,
}

impl<'s, 'a> Frame<'s, 'a> {
    fn new(graph: &'s Graph<'a>, cache: &'s mut Cache, rule: &'s Rule, node: &'s str) -> Self {
        Self {
            graph,
            cache,
            rule,
            node,
            locals: Map::new(),
        }
    }

    fn root(&mut self, expr: &Value) -> Result<Value> {
        self.eval(expr, None, 0)
    }

    fn resolve(&self, alias: &str, row: Option<Row<'a>>) -> Result<&'s str> {
        if alias == self.rule.alias {
            Ok(self.node)
        } else {
            row.ok_or("unbound variable")?.id(alias)
        }
    }

    fn eval(&mut self, expr: &Value, row: Option<Row<'a>>, depth: usize) -> Result<Value> {
        self.graph.spend(1)?;
        if depth > 128 {
            return Err("expression budget exceeded".into());
        }
        let depth = depth + 1;
        if !expr.is_array() {
            let v = expr.get("literal").unwrap_or(expr);
            valid(v)?;
            return Ok(v.clone());
        }
        match text(&expr[0])? {
            "read" => {
                let alias = text(&expr[1])?;
                let key = text(&expr[2])?;
                if alias == "let" {
                    if let Some(v) = self.locals.get(key) {
                        return Ok(v.clone());
                    }
                    let v = self.eval(
                        self.rule.locals.get(key).ok_or("missing local")?,
                        None,
                        depth,
                    )?;
                    self.locals.insert(key.into(), v.clone());
                    return Ok(v);
                }
                let node = self.resolve(alias, row)?;
                let graph = self.graph;
                if graph.providers.contains_key(key) {
                    return graph.derived(self.cache, key, node, depth);
                }
                let props = if alias == "edge" {
                    &graph.input["edges"][node]["properties"]
                } else {
                    // The static checker may not know the far endpoint's actual kind.
                    if matches!(alias, "source" | "target") {
                        let kind = text(&graph.input["nodes"][node]["type"])?;
                        let fields = &graph.input["node_types"][kind]["fields"];
                        if !fields.is_null() {
                            let meta = fields
                                .get(key)
                                .ok_or_else(|| format!("undeclared property {kind}.{key}"))?;
                            if meta.get("authorized").is_some_and(|v| v != true)
                                || matches!(
                                    meta["audience"].as_str(),
                                    Some("hidden" | "self" | "private")
                                )
                            {
                                return Err(format!("non-public field {kind}.{key}"));
                            }
                        }
                    }
                    graph.props.get(node).ok_or("missing node")?
                };
                let v = props
                    .get(key)
                    .ok_or_else(|| format!("missing property {alias}.{key}"))?;
                valid(v)?;
                Ok(v.clone())
            }
            "query" => self.aggregate(expr, row, depth),
            "branch" => {
                let test = boolean(&self.eval(&expr[1], row, depth)?)?;
                self.eval(&expr[if test { 2 } else { 3 }], row, depth)
            }
            "scalar" => {
                let ast = &expr[1];
                let mut args = json!({});
                for (i, arg) in array(&expr[2])?.iter().enumerate() {
                    args[format!("f{i}")] = self.eval(arg, row, depth)?;
                }
                let a = &args["f0"];
                let b = &args["f1"];
                if a.is_array() || a.is_string() {
                    if !same_type(a, b)
                        || !(ast["op"] == "eq"
                            || ast["op"] == "not" && ast["args"][0]["op"] == "eq")
                    {
                        return Err("incompatible comparison".into());
                    }
                    args = json!({"f0":a==b,"f1":true});
                }
                let v = self.cache.vm.compile(ast)?.run(&args)?;
                valid(&v)?;
                Ok(v)
            }
            _ => Err("unknown instruction".into()),
        }
    }

    fn aggregate(&mut self, e: &Value, row: Option<Row<'a>>, depth: usize) -> Result<Value> {
        let op = text(&e[1])?;
        let key = (self.resolve(text(&e[2])?, row)?, text(&e[3])?, text(&e[4])?);
        let mut distinct = BTreeSet::new();
        let mut acc: Option<i128> = None;
        for &r in self.graph.adj.get(&key).into_iter().flatten() {
            self.graph.spend(1)?;
            if e[5] != true && !boolean(&self.eval(&e[5], Some(r), depth)?)? {
                continue;
            }
            match op {
                "exists" | "not_exists" => return Ok(Value::Bool(op == "exists")),
                "count_distinct" => {
                    distinct.insert(r.id(text(&e[6])?)?);
                }
                "min" | "max" | "sum" => {
                    let n = int(&self.eval(&e[7], Some(r), depth)?)? as i128;
                    acc = Some(match op {
                        "min" => acc.unwrap_or(n).min(n),
                        "max" => acc.unwrap_or(n).max(n),
                        _ => acc.unwrap_or(0) + n,
                    });
                }
                _ => return Err("unknown aggregation".into()),
            }
        }
        match op {
            "count_distinct" => Ok(Value::from(distinct.len())),
            "exists" | "not_exists" => Ok(Value::Bool(op == "not_exists")),
            "min" | "max" if acc.is_none() => Ok(Value::from(int(&self.eval(&e[8], row, depth)?)?)),
            _ => exact(acc.unwrap_or(0)),
        }
    }
}

fn same_type(a: &Value, b: &Value) -> bool {
    std::mem::discriminant(a) == std::mem::discriminant(b)
}

/// Takes filtered nodes/edges, lowered rules and either derive order or clock state.
pub fn run(input: &serde_json::Value) -> std::result::Result<serde_json::Value, String> {
    let rules = Vec::<Rule>::deserialize(&input["rules"]).map_err(|e| e.to_string())?;
    let graph = Graph::new(input, &rules)?;
    match text(&input["op"])? {
        "derive" => graph.derive(),
        "settle" => settle::run(graph, &rules),
        _ => Err("unknown evolution operation".into()),
    }
}
