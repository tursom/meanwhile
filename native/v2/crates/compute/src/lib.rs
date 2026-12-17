#![forbid(unsafe_code)]

//! Deterministic graph operators over a caller-supplied, already redacted view.
//! No storage handles or physical graph indices cross this boundary.

use std::collections::{BTreeMap, BTreeSet};

pub use meanwhile_blueprint::EdgeFilter;
use meanwhile_blueprint::{CompiledPackSet, GraphOpSpec};
pub use meanwhile_model::Direction;
use meanwhile_model::{
    BudgetKind, BudgetMeter, CompBitset, CompTypeId, Edge, EntityRef, ErrorCode, Generation,
    KernelError, Node, Value,
};

mod execution;
mod neighborhood;
mod paths;
mod propagation;
mod traversal;

#[derive(Clone, Debug)]
pub struct EdgeSummary {
    pub edge: EntityRef,
    pub src: EntityRef,
    pub dst: EntityRef,
    pub generation: Generation,
    pub comp_bitset: CompBitset,
}

pub trait GraphView {
    fn node(&self, id: EntityRef) -> Result<Option<Node>, KernelError>;
    fn edge(&self, id: EntityRef) -> Result<Option<Edge>, KernelError>;
    fn component(&self, id: EntityRef, comp: CompTypeId) -> Result<Option<Value>, KernelError>;
    fn edges(
        &self,
        node: EntityRef,
        dir: Direction,
        filter: &EdgeFilter,
    ) -> Result<Vec<EdgeSummary>, KernelError>;
}

#[derive(Default, Debug)]
pub struct ReadTracker {
    pub entities: BTreeSet<(EntityRef, Option<CompTypeId>)>,
    pub adj_scans: BTreeSet<(EntityRef, Direction, Option<CompTypeId>)>,
}

#[derive(Clone, Debug, Eq, PartialEq)]
pub struct ComputeHit {
    pub entity: EntityRef,
    pub score: Option<Value>,
    pub depth: u32,
    pub via_edge: Option<EntityRef>,
}

#[derive(Clone, Debug, Eq, PartialEq)]
pub struct ComputeResult {
    pub items: Vec<ComputeHit>,
    pub complete: bool,
    pub truncated_by: Option<BudgetKind>,
    pub pending_overlay_refs: Vec<String>,
}

pub trait GraphOperator: Send + Sync {
    fn name(&self) -> &'static str;
    fn execute(
        &self,
        spec: &GraphOpSpec,
        seeds: &[(EntityRef, Option<Value>)],
        view: &dyn GraphView,
        pack_set: &CompiledPackSet,
        tracker: &mut ReadTracker,
        budget: &mut BudgetMeter,
    ) -> Result<ComputeResult, KernelError>;
}

pub struct OperatorRegistry {
    operators: BTreeMap<&'static str, Box<dyn GraphOperator>>,
}

struct Builtin(&'static str);

fn name_of(spec: &GraphOpSpec) -> &'static str {
    match spec {
        GraphOpSpec::Neighbors { .. } => "neighbors",
        GraphOpSpec::Aggregate { .. } => "aggregate",
        GraphOpSpec::ShortestPath { .. } => "shortest_path",
        GraphOpSpec::Propagate { .. } => "propagate",
        GraphOpSpec::Traverse { .. } => "traverse",
    }
}

impl GraphOperator for Builtin {
    fn name(&self) -> &'static str {
        self.0
    }

    fn execute(
        &self,
        spec: &GraphOpSpec,
        seeds: &[(EntityRef, Option<Value>)],
        view: &dyn GraphView,
        pack_set: &CompiledPackSet,
        tracker: &mut ReadTracker,
        budget: &mut BudgetMeter,
    ) -> Result<ComputeResult, KernelError> {
        execution::run(spec, seeds, view, pack_set, tracker, budget)
    }
}

impl OperatorRegistry {
    pub fn with_builtins() -> Self {
        let operators = [
            "neighbors",
            "aggregate",
            "shortest_path",
            "propagate",
            "traverse",
        ]
        .into_iter()
        .map(|name| (name, Box::new(Builtin(name)) as Box<dyn GraphOperator>))
        .collect();
        Self { operators }
    }

    pub fn register(&mut self, op: Box<dyn GraphOperator>) -> Result<(), KernelError> {
        let name = op.name();
        if name.is_empty() || self.operators.contains_key(name) {
            return Err(invalid("empty or duplicate graph operator name"));
        }
        self.operators.insert(name, op);
        Ok(())
    }

    pub fn execute(
        &self,
        spec: &GraphOpSpec,
        seeds: &[(EntityRef, Option<Value>)],
        view: &dyn GraphView,
        pack_set: &CompiledPackSet,
        tracker: &mut ReadTracker,
        budget: &mut BudgetMeter,
    ) -> Result<ComputeResult, KernelError> {
        let op = self.operators.get(name_of(spec)).ok_or_else(|| {
            KernelError::new(ErrorCode::NotFound, "graph operator not registered")
        })?;
        op.execute(spec, seeds, view, pack_set, tracker, budget)
    }
}

fn invalid(message: &str) -> KernelError {
    KernelError::new(ErrorCode::SchemaInvalid, message)
}
