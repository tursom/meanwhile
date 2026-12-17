#![forbid(unsafe_code)]

use std::collections::{BTreeMap, BTreeSet};

use meanwhile_blueprint::{
    AggregateKind, CompiledPackSet, CyclePolicy, ExprOp::*, ExprPlan, GraphOpSpec, PropagateMerge,
    Reg, SlotRef::*,
};
use meanwhile_compute::*;
use meanwhile_model::{
    BudgetKind, BudgetLimit, BudgetMeter, CompBitset, CompTypeId, Edge, EdgeId, EntityId,
    EntityRef, ErrorCode, Generation, KernelError, Node, NodeId, OverlayId, ScopeId, Value,
    Value::*,
};

#[path = "cases/budgets.rs"]
mod budgets;
#[path = "cases/neighborhood.rs"]
mod neighborhood;
#[path = "cases/paths.rs"]
mod paths;
#[path = "cases/traversal.rs"]
mod traversal;

const DATA: CompTypeId = CompTypeId(2);
const TAG: CompTypeId = CompTypeId(92);
const COST: u32 = 0;
const TRANSFER: u32 = 1;
const GUARD: u32 = 2;
const TAGGED: u32 = 3;
const PLUS: u32 = 4;

fn node(id: &str) -> EntityRef {
    EntityRef::Persistent {
        scope: ScopeId("s".into()),
        id: EntityId::Node(NodeId(id.into())),
    }
}

fn edge(id: &str) -> EntityRef {
    EntityRef::Persistent {
        scope: ScopeId("s".into()),
        id: EntityId::Edge(EdgeId(id.into())),
    }
}

fn bits(ids: &[CompTypeId]) -> CompBitset {
    let mut bits = CompBitset::default();
    for &id in ids {
        assert!(bits.insert(id));
    }
    bits
}

fn plan(ops: Vec<meanwhile_blueprint::ExprOp>, fields: &[&str]) -> ExprPlan {
    ExprPlan {
        max_ops: ops.len() as u32,
        ops,
        fields: fields.iter().map(|s| s.to_string()).collect(),
    }
}

fn plans() -> CompiledPackSet {
    let (a, b, c) = (Reg(0), Reg(1), Reg(2));
    let field = |name| {
        plan(
            vec![LoadSlot(a, CurrentEdge), GetField(b, a, DATA, 0), Return(b)],
            &[name],
        )
    };
    CompiledPackSet {
        expr_plans: vec![
            field("cost"),
            plan(
                vec![
                    LoadSlot(a, Accumulator),
                    LoadSlot(b, CurrentEdge),
                    GetField(b, b, DATA, 0),
                    Mul(a, a, b),
                    LoadConst(c, Int(100)),
                    Div(a, a, c),
                    Return(a),
                ],
                &["factor"],
            ),
            field("pass"),
            plan(
                vec![LoadSlot(a, CurrentNode), HasComp(b, a, TAG), Return(b)],
                &[],
            ),
            plan(
                vec![
                    LoadSlot(a, Accumulator),
                    LoadSlot(b, CurrentEdge),
                    GetField(b, b, DATA, 0),
                    Add(a, a, b),
                    Return(a),
                ],
                &["cost"],
            ),
        ],
        ..Default::default()
    }
}

#[derive(Default)]
struct Graph {
    nodes: BTreeSet<EntityRef>,
    links: Vec<EdgeSummary>,
    fields: BTreeMap<(EntityRef, CompTypeId), Value>,
}

type Seeds = [(EntityRef, Option<Value>)];

impl Graph {
    fn new(rows: &[(&str, &str, &str, i64, i64)]) -> Self {
        let mut graph = Self::default();
        for &(id, from, to, cost, factor) in rows {
            graph.nodes.extend([node(from), node(to)]);
            graph.links.push(EdgeSummary {
                edge: edge(id),
                src: node(from),
                dst: node(to),
                generation: Generation(1),
                comp_bitset: bits(&[DATA]),
            });
            graph.fields.insert(
                (edge(id), DATA),
                Map(BTreeMap::from([
                    ("cost".into(), Int(cost)),
                    ("factor".into(), Int(factor)),
                    ("pass".into(), Bool(true)),
                ])),
            );
        }
        graph
    }

    fn set(&mut self, id: &str, key: &str, value: Value) {
        let Map(fields) = self.fields.get_mut(&(edge(id), DATA)).unwrap() else {
            unreachable!()
        };
        fields.insert(key.to_string(), value);
    }

    fn execute(
        &self,
        spec: &GraphOpSpec,
        seeds: &Seeds,
        budget: &mut BudgetMeter,
        tracker: &mut ReadTracker,
    ) -> Result<ComputeResult, KernelError> {
        OperatorRegistry::with_builtins().execute(spec, seeds, self, &plans(), tracker, budget)
    }

    fn run(&self, spec: &GraphOpSpec, seeds: &Seeds) -> ComputeResult {
        self.execute(
            spec,
            seeds,
            &mut BudgetMeter::new(Default::default()),
            &mut ReadTracker::default(),
        )
        .unwrap()
    }
}

impl GraphView for Graph {
    fn node(&self, id: EntityRef) -> Result<Option<Node>, KernelError> {
        if !self.nodes.contains(&id) {
            return Ok(None);
        }
        let (EntityRef::Persistent {
            id: EntityId::Node(id),
            ..
        }
        | EntityRef::Ephemeral {
            id: EntityId::Node(id),
            ..
        }) = id
        else {
            unreachable!()
        };
        Ok(Some(Node {
            id,
            generation: Generation(1),
            components: BTreeMap::new(),
        }))
    }
    fn edge(&self, _: EntityRef) -> Result<Option<Edge>, KernelError> {
        panic!("an adjacency summary does not require loading an edge body")
    }
    fn component(&self, id: EntityRef, comp: CompTypeId) -> Result<Option<Value>, KernelError> {
        Ok(self.fields.get(&(id, comp)).cloned())
    }
    fn edges(
        &self,
        id: EntityRef,
        dir: Direction,
        filter: &EdgeFilter,
    ) -> Result<Vec<EdgeSummary>, KernelError> {
        let mut out = Vec::new();
        for e in &self.links {
            if filter
                .primary_comp
                .is_some_and(|c| !e.comp_bitset.contains(c))
            {
                continue;
            }
            if dir != Direction::Incoming && e.src == id {
                out.push(e.clone());
            }
            if dir != Direction::Outgoing && e.dst == id {
                out.push(e.clone());
            }
        }
        Ok(out)
    }
}

fn neighbors(limit: u32) -> GraphOpSpec {
    GraphOpSpec::Neighbors {
        direction: Direction::Outgoing,
        edge_filter: EdgeFilter::default(),
        edge_guard: None,
        node_filter: None,
        limit,
    }
}

fn shortest() -> GraphOpSpec {
    GraphOpSpec::ShortestPath {
        direction: Direction::Outgoing,
        edge_filter: EdgeFilter::default(),
        edge_guard: None,
        cost_expr: COST,
        target_filter: None,
        max_cost: None,
        budget: BudgetLimit::default(),
    }
}

fn propagate(merge: PropagateMerge, cycle: CyclePolicy) -> GraphOpSpec {
    GraphOpSpec::Propagate {
        direction: Direction::Outgoing,
        edge_filter: EdgeFilter::default(),
        edge_guard: None,
        hop_step: TRANSFER,
        threshold: Int(1),
        merge,
        cycle,
        budget: BudgetLimit::default(),
    }
}

fn traverse(depth: u32) -> GraphOpSpec {
    GraphOpSpec::Traverse {
        direction: Direction::Outgoing,
        edge_filter: EdgeFilter::default(),
        edge_guard: None,
        node_filter: None,
        overlay_ref_comp: None,
        max_depth: depth,
        budget: BudgetLimit::default(),
    }
}

fn at<'a>(result: &'a ComputeResult, id: &str) -> &'a ComputeHit {
    result
        .items
        .iter()
        .find(|hit| hit.entity == node(id))
        .unwrap()
}

#[test]
fn registry_rejects_duplicates_without_replacing_a_builtin() {
    struct Duplicate;
    impl GraphOperator for Duplicate {
        fn name(&self) -> &'static str {
            "neighbors"
        }
        fn execute(
            &self,
            _: &GraphOpSpec,
            _: &Seeds,
            _: &dyn GraphView,
            _: &CompiledPackSet,
            _: &mut ReadTracker,
            _: &mut BudgetMeter,
        ) -> Result<ComputeResult, KernelError> {
            unreachable!()
        }
    }
    let mut registry = OperatorRegistry::with_builtins();
    assert_eq!(
        registry.register(Box::new(Duplicate)).unwrap_err().code,
        ErrorCode::SchemaInvalid
    );
    let result = registry
        .execute(
            &neighbors(1),
            &[],
            &Graph::default(),
            &plans(),
            &mut ReadTracker::default(),
            &mut BudgetMeter::new(Default::default()),
        )
        .unwrap();
    assert!(result.complete && result.items.is_empty());
}
