use super::*;
use meanwhile_blueprint::{
    CompiledCompSchema, CyclePolicy, EdgeFilter, ExprOp::*, ExprPlan, FieldSchema, PropagateMerge,
    Reg, SlotRef::*, TargetKind,
};
use meanwhile_store::{initialize_graph, PatchOp, Receipt, ScopedChangeSet};
use sha2::{Digest, Sha256};

const META: CompTypeId = CompTypeId(0);
pub(super) const LINK: CompTypeId = CompTypeId(1);
const OTHER: CompTypeId = CompTypeId(2);
pub(super) const PLAIN: CompTypeId = CompTypeId(3);

pub(super) fn packs() -> CompiledPackSet {
    let mut p = CompiledPackSet::default();
    for id in [META, LINK, OTHER, PLAIN] {
        let mut fields = vec![("tag", "str")];
        if id != META {
            fields.extend([("cost", "int"), ("limit", "int")]);
        }
        p.comp_schemas.insert(
            id,
            CompiledCompSchema {
                target: if id == META {
                    TargetKind::Node
                } else {
                    TargetKind::Edge
                },
                edge_index: id == LINK || id == OTHER,
                ephemeral: false,
                role: Default::default(),
                fields: fields
                    .into_iter()
                    .map(|(k, ty)| {
                        (
                            k.into(),
                            FieldSchema {
                                ty: ty.into(),
                                min: None,
                                max: None,
                                default: None,
                            },
                        )
                    })
                    .collect(),
                requires: vec![],
            },
        );
    }
    let (a, b, c) = (Reg(0), Reg(1), Reg(2));
    for ops in [
        vec![
            LoadSlot(a, CurrentEdge),
            GetField(b, a, LINK, 0),
            GetField(c, a, LINK, 1),
            Le(a, b, c),
            Return(a),
        ],
        vec![LoadSlot(a, CurrentEdge), GetField(b, a, LINK, 0), Return(b)],
        vec![
            LoadSlot(a, CurrentEdge),
            GetField(b, a, LINK, 0),
            LoadSlot(c, Accumulator),
            Add(a, b, c),
            Return(a),
        ],
    ] {
        p.expr_plans.push(ExprPlan {
            max_ops: ops.len() as u32,
            ops,
            fields: vec!["cost".into(), "limit".into()],
        });
    }
    p
}

pub(super) fn scope() -> ScopeId {
    ScopeId("bench".into())
}
pub(super) fn token(tags: bool) -> AuthorityToken {
    let grant = ScopeGrant {
        perms: [ActionPerm::Read].into(),
        allowed_tags: tags.then(|| [("tag".into(), ["ok".into()].into())].into()),
        ..Default::default()
    };
    AuthorityToken {
        principal: "bench".into(),
        purpose: Purpose::UserQuery,
        auth_epoch: 1,
        scope_grants: [(scope(), grant)].into(),
    }
}
pub(super) fn seed(i: u32) -> EntityRef {
    EntityRef::Persistent {
        scope: scope(),
        id: EntityId::Node(node(i)),
    }
}
pub(super) fn node(i: u32) -> NodeId {
    NodeId(format!("n{i:010}"))
}
pub(super) fn edge(i: u64, src: u32, dst: u32, comp: CompTypeId) -> Edge {
    let fields = Value::Map(
        [
            ("tag".into(), Value::Str("ok".into())),
            ("cost".into(), Value::Int(1)),
            ("limit".into(), Value::Int(2)),
        ]
        .into(),
    );
    Edge {
        id: EdgeId(format!("e{i:020}")),
        src: node(src),
        dst: node(dst),
        generation: Generation(1),
        components: [(comp, fields)].into(),
    }
}

// Wrap entities as we build them so single-scope trials need no second copy.
pub(super) fn graph<N, E>(
    c: &Config,
    kind: &str,
    wrap_node: impl Fn(Node) -> N,
    wrap_edge: impl Fn(Edge) -> E,
) -> (Vec<N>, Vec<E>) {
    let hub = kind == "hub";
    let nodes = (0..c.nodes)
        .chain(hub.then_some(c.nodes))
        .map(|i| {
            let tag = Value::Map([("tag".into(), Value::Str("ok".into()))].into());
            wrap_node(Node {
                id: node(i),
                generation: Generation(1),
                components: [(META, tag)].into(),
            })
        })
        .collect();
    // A breadth-first tree near the root; wrap leaves back into the same scope.
    let mut edges = Vec::new();
    for src in 0..c.nodes {
        for j in 0..c.degree {
            let i = src as u64 * c.degree as u64 + j as u64;
            let comp = if kind == "mixed" && i == 0 {
                PLAIN
            } else {
                LINK
            };
            edges.push(wrap_edge(edge(
                i,
                src,
                ((i + 1) % c.nodes as u64) as u32,
                comp,
            )));
        }
    }
    if hub {
        for i in 0..c.hub_edges {
            let comp = if i % 2 == 0 { LINK } else { OTHER };
            edges.push(wrap_edge(edge(
                edges.len() as u64,
                c.nodes,
                i % c.nodes,
                comp,
            )));
        }
    }
    (nodes, edges)
}

pub(super) fn populate(db: &dyn WorldStore, c: &Config, kind: &str) -> Result<()> {
    let (nodes, edges) = graph(c, kind, |n| (scope(), n), |e| (scope(), e));
    initialize_graph(db, nodes, edges, vec![])?;
    Ok(())
}

pub(super) fn insertion(c: &Config, rev: u64) -> (ScopedChangeSet, Receipt) {
    let id = c.nodes as u64 * c.degree as u64 + c.hub_edges as u64 + rev;
    put_edge(edge(id, c.nodes, (rev % c.nodes as u64) as u32, LINK), rev)
}

pub(super) fn put_edge(edge: Edge, rev: u64) -> (ScopedChangeSet, Receipt) {
    let patch = PatchOp::PutEdge {
        scope: scope(),
        edge,
    };
    let receipt = Receipt {
        request_id: format!("add-{rev}"),
        request_digest: Hash32(Sha256::digest(rev.to_be_bytes()).into()),
        revision: Revision(rev + 1),
        payload: Value::Null,
    };
    (
        ScopedChangeSet {
            patches: vec![patch],
            outbox: vec![],
        },
        receipt,
    )
}

pub(super) fn spec(
    op: &str,
    hops: u32,
    guard: bool,
    primary_comp: Option<CompTypeId>,
) -> GraphOpSpec {
    directed_spec(op, hops, guard, primary_comp, Direction::Outgoing)
}

pub(super) fn directed_spec(
    op: &str,
    hops: u32,
    guard: bool,
    primary_comp: Option<CompTypeId>,
    direction: Direction,
) -> GraphOpSpec {
    let edge_filter = EdgeFilter {
        primary_comp,
        ..Default::default()
    };
    let edge_guard = guard.then_some(0);
    let budget = BudgetLimit::default();
    match op {
        "bfs" => GraphOpSpec::Traverse {
            direction,
            edge_filter,
            edge_guard,
            node_filter: None,
            overlay_ref_comp: None,
            max_depth: hops,
            budget,
        },
        "shortest_path" => GraphOpSpec::ShortestPath {
            direction,
            edge_filter,
            edge_guard,
            cost_expr: 1,
            target_filter: None,
            max_cost: Some(Value::Int(hops.into())),
            budget,
        },
        "propagate" => GraphOpSpec::Propagate {
            direction,
            edge_filter,
            edge_guard,
            hop_step: 2,
            threshold: Value::Int(hops.into()),
            merge: PropagateMerge::MinCost,
            cycle: CyclePolicy::AllowBounded,
            budget,
        },
        _ => unreachable!(),
    }
}
