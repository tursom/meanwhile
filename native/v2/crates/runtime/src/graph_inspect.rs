//! Permission-redacted, bounded world graph inspection for Studio and pack views.
//! Unreadable scopes are never loaded; all filtering, search, component catalogs,
//! and truncation counters operate strictly on post-redaction entities.
use crate::view::{self, View, WorkingSetOverlay};
use meanwhile_blueprint::CompiledPackSet;
use meanwhile_compute::{EdgeFilter, GraphView};
use meanwhile_model::{
    ActionPerm, AuthorityToken, BudgetKind, BudgetMeter, CompTypeId, Direction, EntityId, EntityRef,
    ErrorCode, KernelError, ScopeId, Value,
};
use meanwhile_store::Snapshot;
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, BTreeSet, VecDeque};

const MAX_NODES_LIMIT: u32 = 1000;
const MAX_EDGES_LIMIT: u32 = 2000;
const MAX_HOPS_LIMIT: u32 = 4;
const MAX_SCAN_NODES: usize = 20_000;
const MAX_SCAN_EDGES: usize = 50_000;

#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct GraphInspectRequest {
    pub token: AuthorityToken,
    #[serde(default)]
    pub scope: Option<ScopeId>,
    #[serde(default)]
    pub seeds: Vec<EntityRef>,
    #[serde(default)]
    pub hops: u32,
    #[serde(default = "default_true")]
    pub include_isolated: bool,
    #[serde(default)]
    pub node_comps: Vec<String>,
    #[serde(default)]
    pub exclude_node_comps: Vec<String>,
    #[serde(default)]
    pub edge_comps: Vec<String>,
    #[serde(default)]
    pub exclude_edge_comps: Vec<String>,
    #[serde(default)]
    pub search: Option<String>,
    #[serde(default = "default_max_nodes")]
    pub max_nodes: u32,
    #[serde(default = "default_max_edges")]
    pub max_edges: u32,
}

fn default_true() -> bool {
    true
}
fn default_max_nodes() -> u32 {
    200
}
fn default_max_edges() -> u32 {
    500
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize)]
pub struct WorldGraphNode {
    pub id: EntityRef,
    pub comps: Vec<String>,
    pub props: BTreeMap<String, BTreeMap<String, Value>>,
    pub degree: usize,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize)]
pub struct WorldGraphEdge {
    pub id: EntityRef,
    pub src: EntityRef,
    pub dst: EntityRef,
    pub comps: Vec<String>,
    pub props: BTreeMap<String, BTreeMap<String, Value>>,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize)]
pub struct WorldGraphResult {
    pub revision: u64,
    pub nodes: Vec<WorldGraphNode>,
    pub edges: Vec<WorldGraphEdge>,
    pub node_comps: Vec<String>,
    pub edge_comps: Vec<String>,
    pub truncated: bool,
    pub omitted_nodes: usize,
    pub omitted_edges: usize,
}

fn id_text(entity: &EntityRef) -> &str {
    match entity {
        EntityRef::Persistent { id, .. } | EntityRef::Ephemeral { id, .. } => match id {
            EntityId::Node(id) => &id.0,
            EntityId::Edge(id) => &id.0,
        },
    }
}

fn entity_scope(entity: &EntityRef) -> Option<&ScopeId> {
    match entity {
        EntityRef::Persistent { scope, .. } => Some(scope),
        EntityRef::Ephemeral { .. } => None,
    }
}

fn extract_components(
    components: &BTreeMap<CompTypeId, Value>,
    names: &BTreeMap<CompTypeId, String>,
) -> (Vec<String>, BTreeMap<String, BTreeMap<String, Value>>) {
    let mut comps = Vec::with_capacity(components.len());
    let mut props = BTreeMap::new();
    for (id, value) in components {
        let Some(name) = names.get(id) else {
            continue;
        };
        comps.push(name.clone());
        let fields = match value {
            Value::Map(map) => map.clone(),
            other => BTreeMap::from([("_value".to_string(), other.clone())]),
        };
        props.insert(name.clone(), fields);
    }
    comps.sort();
    (comps, props)
}

fn matches_comp_filter(comps: &[String], include: &BTreeSet<String>, exclude: &BTreeSet<String>) -> bool {
    if !include.is_empty() && !comps.iter().any(|c| include.contains(c)) {
        return false;
    }
    if comps.iter().any(|c| exclude.contains(c)) {
        return false;
    }
    true
}

fn value_contains_query(value: &Value, needle: &str, depth: usize) -> bool {
    if depth > 4 {
        return false;
    }
    match value {
        Value::Str(s) => s.to_lowercase().contains(needle),
        Value::List(items) => items.iter().any(|v| value_contains_query(v, needle, depth + 1)),
        Value::Map(fields) => fields.values().any(|v| value_contains_query(v, needle, depth + 1)),
        _ => false,
    }
}

fn matches_search(
    entity: &EntityRef,
    comps: &[String],
    props: &BTreeMap<String, BTreeMap<String, Value>>,
    needle: Option<&str>,
) -> bool {
    let Some(needle) = needle else {
        return true;
    };
    if id_text(entity).to_lowercase().contains(needle) {
        return true;
    }
    if comps.iter().any(|c| c.to_lowercase().contains(needle)) {
        return true;
    }
    props
        .values()
        .flat_map(|m| m.values())
        .any(|v| value_contains_query(v, needle, 0))
}

fn target_scopes(req: &GraphInspectRequest) -> Vec<ScopeId> {
    if let Some(scope) = &req.scope {
        let allowed = req
            .token
            .scope_grants
            .get(scope)
            .is_some_and(|g| g.perms.contains(&ActionPerm::Read));
        return if allowed {
            vec![scope.clone()]
        } else {
            vec![]
        };
    }
    req.token
        .scope_grants
        .iter()
        .filter_map(|(scope, grant)| grant.perms.contains(&ActionPerm::Read).then_some(scope.clone()))
        .collect()
}

pub fn inspect_graph(
    snapshot: &dyn Snapshot,
    packs: &CompiledPackSet,
    req: GraphInspectRequest,
) -> Result<WorldGraphResult, KernelError> {
    let working = WorkingSetOverlay::new();
    let view = view::view(snapshot, packs, &req.token, &working, &[])?;
    inspect_in_view(snapshot, packs, &req, &view, None)
}

pub(super) fn local_graph(
    snapshot: &dyn Snapshot,
    packs: &CompiledPackSet,
    view: &View<'_>,
    token: &AuthorityToken,
    seeds: Vec<EntityRef>,
    budget: &mut BudgetMeter,
) -> Result<WorldGraphResult, KernelError> {
    let mut req = GraphInspectRequest {
        token: token.clone(),
        scope: None,
        seeds,
        hops: 1,
        include_isolated: true,
        node_comps: vec![],
        exclude_node_comps: vec![],
        edge_comps: vec![],
        exclude_edge_comps: vec![],
        search: None,
        max_nodes: 20,
        max_edges: 40,
    };
    // Snapshot visits in ID order. Only visible nodes may fill the window,
    // including its one lookahead for truncation. Never inspect raw fields.
    if req.seeds.is_empty() {
        for scope in view.scopes() {
            snapshot.visit_scope_entities(&scope, &mut |id, _, _| {
                if req.seeds.len() <= req.max_nodes as usize
                    && matches!(
                        id,
                        EntityRef::Persistent {
                            id: EntityId::Node(_),
                            ..
                        }
                    )
                    && view.visible(id)?
                {
                    req.seeds.push(id.clone());
                }
                Ok(())
            })?;
            if req.seeds.len() > req.max_nodes as usize {
                break;
            }
        }
    }
    inspect_in_view(snapshot, packs, &req, view, Some(budget))
}

fn charge_entity(
    budget: &mut BudgetMeter,
    entity: &EntityRef,
    components: &BTreeMap<CompTypeId, Value>,
) -> Result<(), KernelError> {
    if matches!(
        entity,
        EntityRef::Persistent {
            id: EntityId::Node(_),
            ..
        }
    ) {
        budget.charge(BudgetKind::Nodes, 1)?;
    }
    budget.charge(
        BudgetKind::Bytes,
        Value::Ref(entity.clone()).canonical_bytes().len() as u64,
    )?;
    for value in components.values() {
        budget.charge(BudgetKind::Bytes, value.canonical_bytes().len() as u64)?;
    }
    Ok(())
}

fn inspect_in_view(
    snapshot: &dyn Snapshot,
    packs: &CompiledPackSet,
    req: &GraphInspectRequest,
    view: &View<'_>,
    mut budget: Option<&mut BudgetMeter>,
) -> Result<WorldGraphResult, KernelError> {
    let max_nodes = req.max_nodes.clamp(1, MAX_NODES_LIMIT) as usize;
    let max_edges = req.max_edges.clamp(1, MAX_EDGES_LIMIT) as usize;
    let hops = req.hops.min(MAX_HOPS_LIMIT);
    let node_inc: BTreeSet<String> = req.node_comps.iter().cloned().collect();
    let node_exc: BTreeSet<String> = req.exclude_node_comps.iter().cloned().collect();
    let edge_inc: BTreeSet<String> = req.edge_comps.iter().cloned().collect();
    let edge_exc: BTreeSet<String> = req.exclude_edge_comps.iter().cloned().collect();
    let needle = req
        .search
        .as_deref()
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(str::to_lowercase);

    let comp_names: BTreeMap<CompTypeId, String> = packs
        .comp_by_name
        .iter()
        .map(|(name, id)| (*id, name.clone()))
        .collect();

    let scopes = target_scopes(req);
    let scope_set: BTreeSet<ScopeId> = scopes.iter().cloned().collect();
    if scope_set.is_empty() {
        return Ok(WorldGraphResult {
            revision: snapshot.revision().0,
            nodes: vec![],
            edges: vec![],
            node_comps: vec![],
            edge_comps: vec![],
            truncated: false,
            omitted_nodes: 0,
            omitted_edges: 0,
        });
    }

    let mut observed_node_comps = BTreeSet::new();
    let mut observed_edge_comps = BTreeSet::new();
    let mut candidate_nodes: BTreeMap<EntityRef, WorldGraphNode> = BTreeMap::new();
    let mut candidate_edges: BTreeMap<EntityRef, WorldGraphEdge> = BTreeMap::new();
    let mut scan_truncated = false;

    if hops > 0 {
        let mut visited: BTreeSet<EntityRef> = BTreeSet::new();
        let mut queue: VecDeque<(EntityRef, u32)> = VecDeque::new();
        let filter = EdgeFilter::default();

        for seed in &req.seeds {
            if !entity_scope(seed).is_some_and(|s| scope_set.contains(s)) {
                continue;
            }
            if !visited.insert(seed.clone()) {
                continue;
            }
            let Some(node) = view.node(seed.clone())? else {
                continue;
            };
            if let Some(meter) = budget.as_deref_mut() {
                if candidate_nodes.len() >= max_nodes {
                    scan_truncated = true;
                    break;
                }
                meter.charge(BudgetKind::Scans, 1)?;
                meter.charge(BudgetKind::Frontier, queue.len() as u64 + 1)?;
                charge_entity(meter, seed, &node.components)?;
            }
            let (comps, props) = extract_components(&node.components, &comp_names);
            observed_node_comps.extend(comps.iter().cloned());
            if !comps.iter().any(|c| node_exc.contains(c)) {
                candidate_nodes.insert(
                    seed.clone(),
                    WorldGraphNode {
                        id: seed.clone(),
                        comps,
                        props,
                        degree: 0,
                    },
                );
                queue.push_back((seed.clone(), 0));
            }
        }

        while let Some((current, depth)) = queue.pop_front() {
            if depth >= hops {
                continue;
            }
            let summaries = if let Some(meter) = budget.as_deref_mut() {
                let mut edges = Vec::new();
                let scan = view.try_adjacent(&current, Direction::Both, &filter, |edge| {
                    meter.charge(BudgetKind::Scans, 1)?;
                    meter.charge(BudgetKind::Hops, u64::from(depth + 1))?;
                    if edges.len() >= max_edges {
                        return Err(None);
                    }
                    edges.push(edge.clone());
                    Ok(())
                });
                match scan {
                    Err(Some(e)) => return Err(e),
                    Err(None) => scan_truncated = true,
                    Ok(_) => {}
                }
                edges
            } else {
                view.edges(current, Direction::Both, &filter)?
            };
            for summary in summaries {
                if candidate_edges.len() >= MAX_SCAN_EDGES {
                    scan_truncated = true;
                    break;
                }
                if candidate_edges.contains_key(&summary.edge) {
                    continue;
                }
                if budget.is_some() && candidate_edges.len() >= max_edges {
                    scan_truncated = true;
                    break;
                }
                let Some(edge) = view.edge(summary.edge.clone())? else {
                    continue;
                };
                if !entity_scope(&summary.src).is_some_and(|s| scope_set.contains(s))
                    || !entity_scope(&summary.dst).is_some_and(|s| scope_set.contains(s))
                {
                    continue;
                }
                let (ecomps, eprops) = extract_components(&edge.components, &comp_names);
                observed_edge_comps.extend(ecomps.iter().cloned());
                if !matches_comp_filter(&ecomps, &edge_inc, &edge_exc) {
                    continue;
                }
                let mut endpoints_ok = true;
                for peer in [&summary.src, &summary.dst] {
                    if candidate_nodes.contains_key(peer) {
                        continue;
                    }
                    if candidate_nodes.len() >= MAX_SCAN_NODES
                        || (budget.is_some() && candidate_nodes.len() >= max_nodes)
                    {
                        scan_truncated = true;
                        endpoints_ok = false;
                        break;
                    }
                    let Some(node) = view.node(peer.clone())? else {
                        endpoints_ok = false;
                        break;
                    };
                    if let Some(meter) = budget.as_deref_mut() {
                        meter.charge(BudgetKind::Frontier, queue.len() as u64 + 1)?;
                        charge_entity(meter, peer, &node.components)?;
                    }
                    let (ncomps, nprops) = extract_components(&node.components, &comp_names);
                    observed_node_comps.extend(ncomps.iter().cloned());
                    if !matches_comp_filter(&ncomps, &node_inc, &node_exc)
                        || !matches_search(peer, &ncomps, &nprops, needle.as_deref())
                    {
                        endpoints_ok = false;
                        break;
                    }
                    candidate_nodes.insert(
                        peer.clone(),
                        WorldGraphNode {
                            id: peer.clone(),
                            comps: ncomps,
                            props: nprops,
                            degree: 0,
                        },
                    );
                    if visited.insert(peer.clone()) {
                        queue.push_back((peer.clone(), depth + 1));
                    }
                }
                if endpoints_ok {
                    if let Some(meter) = budget.as_deref_mut() {
                        charge_entity(meter, &summary.edge, &edge.components)?;
                    }
                    candidate_edges.insert(
                        summary.edge.clone(),
                        WorldGraphEdge {
                            id: summary.edge,
                            src: summary.src,
                            dst: summary.dst,
                            comps: ecomps,
                            props: eprops,
                        },
                    );
                }
            }
            if scan_truncated && (budget.is_none() || candidate_edges.len() >= max_edges) {
                break;
            }
        }
    } else {
        let mut raw_nodes = Vec::new();
        let mut raw_edges = Vec::new();
        for scope in &scopes {
            snapshot.visit_scope_entities(scope, &mut |entity, _, _| {
                match entity {
                    EntityRef::Persistent {
                        id: EntityId::Node(_), ..
                    } => {
                        if raw_nodes.len() < MAX_SCAN_NODES {
                            raw_nodes.push(entity.clone());
                        } else {
                            scan_truncated = true;
                        }
                    }
                    EntityRef::Persistent {
                        id: EntityId::Edge(_), ..
                    } => {
                        if raw_edges.len() < MAX_SCAN_EDGES {
                            raw_edges.push(entity.clone());
                        } else {
                            scan_truncated = true;
                        }
                    }
                    _ => {}
                }
                Ok(())
            })?;
        }

        for node_ref in raw_nodes {
            let Some(node) = view.node(node_ref.clone())? else {
                continue;
            };
            let (comps, props) = extract_components(&node.components, &comp_names);
            observed_node_comps.extend(comps.iter().cloned());
            if !matches_comp_filter(&comps, &node_inc, &node_exc) {
                continue;
            }
            if !matches_search(&node_ref, &comps, &props, needle.as_deref()) {
                continue;
            }
            candidate_nodes.insert(
                node_ref.clone(),
                WorldGraphNode {
                    id: node_ref,
                    comps,
                    props,
                    degree: 0,
                },
            );
        }

        for edge_ref in raw_edges {
            let Some(edge) = view.edge(edge_ref.clone())? else {
                continue;
            };
            let Some((src, dst)) = view.visible_endpoints(&edge_ref)? else {
                continue;
            };
            let (comps, props) = extract_components(&edge.components, &comp_names);
            observed_edge_comps.extend(comps.iter().cloned());
            if !candidate_nodes.contains_key(&src) || !candidate_nodes.contains_key(&dst) {
                continue;
            }
            if !matches_comp_filter(&comps, &edge_inc, &edge_exc) {
                continue;
            }
            candidate_edges.insert(
                edge_ref.clone(),
                WorldGraphEdge {
                    id: edge_ref,
                    src,
                    dst,
                    comps,
                    props,
                },
            );
        }
    }

    // Compute visible degrees against matching edges before pruning isolated nodes.
    let mut degrees: BTreeMap<EntityRef, usize> = BTreeMap::new();
    for edge in candidate_edges.values() {
        *degrees.entry(edge.src.clone()).or_default() += 1;
        *degrees.entry(edge.dst.clone()).or_default() += 1;
    }
    if !req.include_isolated {
        let seed_set: BTreeSet<&EntityRef> = if hops > 0 {
            req.seeds.iter().collect()
        } else {
            BTreeSet::new()
        };
        candidate_nodes.retain(|id, _| degrees.contains_key(id) || seed_set.contains(id));
    }

    let total_nodes = candidate_nodes.len();
    let mut kept_nodes: BTreeMap<EntityRef, WorldGraphNode> = BTreeMap::new();
    for (id, mut node) in candidate_nodes.into_iter().take(max_nodes) {
        node.degree = 0;
        kept_nodes.insert(id, node);
    }
    let omitted_nodes = total_nodes.saturating_sub(kept_nodes.len());

    let mut kept_edges = Vec::new();
    let mut omitted_edges = 0usize;
    for edge in candidate_edges.into_values() {
        if !kept_nodes.contains_key(&edge.src) || !kept_nodes.contains_key(&edge.dst) {
            continue;
        }
        if kept_edges.len() < max_edges {
            if let Some(n) = kept_nodes.get_mut(&edge.src) {
                n.degree += 1;
            }
            if edge.dst != edge.src {
                if let Some(n) = kept_nodes.get_mut(&edge.dst) {
                    n.degree += 1;
                }
            }
            kept_edges.push(edge);
        } else {
            omitted_edges += 1;
        }
    }

    let truncated = scan_truncated || omitted_nodes > 0 || omitted_edges > 0;
    Ok(WorldGraphResult {
        revision: snapshot.revision().0,
        nodes: kept_nodes.into_values().collect(),
        edges: kept_edges,
        node_comps: observed_node_comps.into_iter().collect(),
        edge_comps: observed_edge_comps.into_iter().collect(),
        truncated,
        omitted_nodes,
        omitted_edges,
    })
}

pub fn unsupported_graph_error() -> KernelError {
    KernelError::new(ErrorCode::GuardRejected, "world graph unavailable")
}
