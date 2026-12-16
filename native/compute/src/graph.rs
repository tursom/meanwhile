use crate::{fields, flag, int, name, names, Result};
use petgraph::stable_graph::{EdgeIndex, NodeIndex, StableDiGraph};
use serde_json::{json, Value};
use std::collections::{BTreeMap, BTreeSet};

// One live generation per local name and kind in a view. Indices never leave it.
pub(crate) struct View<'a> {
    pub graph: StableDiGraph<&'a Value, &'a Value>,
    pub nodes: BTreeMap<&'a str, NodeIndex>,
    pub edges: BTreeMap<&'a str, EdgeIndex>,
}

pub fn reference(v: &Value) -> Result<&str> {
    fields(v, "id gen")?;
    int(&v["gen"], 1, i64::MAX)?;
    name(&v["id"])
}

pub fn identity(row: &Value) -> Value {
    json!({"id":row["id"], "gen":row["gen"]})
}

fn records<'a>(rows: &'a Value, allowed: &str) -> Result<BTreeMap<&'a str, &'a Value>> {
    let mut index = BTreeMap::new();
    for row in rows.as_array().ok_or("expected graph records")? {
        fields(row, allowed)?;
        let id = name(&row["id"])?;
        if id.chars().count() > 64 || index.insert(id, row).is_some() {
            return Err("invalid or duplicate local ID".into());
        }
        int(&row["gen"], 1, i64::MAX)?;
        name(&row["type"])?;
        row["attrs"].as_object().ok_or("expected attributes")?;
    }
    Ok(index)
}

impl<'a> View<'a> {
    pub fn new(input: &'a Value) -> Result<Self> {
        if !flag(input, "complete", true)? || flag(input, "truncated", false)? {
            return Err("incomplete graph".into());
        }
        if let Some(scope) = input.get("scope") {
            reference(scope)?;
        }
        let nodes = records(&input["nodes"], "id gen type attrs")?;
        let edges = records(&input["edges"], "id gen type attrs source target")?;
        let mut graph = StableDiGraph::with_capacity(nodes.len(), edges.len());
        let nodes = nodes
            .into_iter()
            .map(|(id, row)| (id, graph.add_node(row)))
            .collect();
        let mut view = Self {
            graph,
            nodes,
            edges: BTreeMap::new(),
        };
        for (id, row) in edges {
            let a = view.resolve(&row["source"])?;
            let b = view.resolve(&row["target"])?;
            view.edges.insert(id, view.graph.add_edge(a, b, row));
        }
        Ok(view)
    }

    pub fn resolve(&self, endpoint: &Value) -> Result<NodeIndex> {
        let id = reference(endpoint)?;
        self.nodes
            .get(id)
            .copied()
            .filter(|&i| self.graph[i]["gen"] == endpoint["gen"])
            .ok_or_else(|| "external or stale endpoint".into())
    }

    pub fn id(&self, i: NodeIndex) -> &'a str {
        self.graph[i]["id"].as_str().expect("validated id")
    }
}

pub struct Types<'a>(Option<BTreeSet<&'a str>>);

impl<'a> Types<'a> {
    pub fn parse(spec: &'a Value) -> Result<Self> {
        let allowed = spec.get("allowed_types").map(names).transpose()?;
        Ok(Self(allowed.map(|a| a.into_iter().collect())))
    }

    pub fn accepts(&self, edge: &Value) -> bool {
        match &self.0 {
            None => true,
            Some(set) => set.contains(edge["type"].as_str().expect("validated type")),
        }
    }
}
