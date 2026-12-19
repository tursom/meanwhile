use std::cell::RefCell;
use std::collections::BTreeSet;

use meanwhile_blueprint::{CompiledPackSet, ExprPlanId, GraphOpSpec};
use meanwhile_model::{
    BudgetKind, BudgetLimit, BudgetMeter, CompTypeId, Decimal40, EntityRef, ErrorCode, KernelError,
    Value,
};
use meanwhile_vm::{EvalContext, ScalarVm};

use crate::{invalid, ComputeHit, ComputeResult, Direction, EdgeFilter, GraphView, ReadTracker};

pub(crate) type Seed = (EntityRef, Option<Value>);
pub(crate) type Result<T> = std::result::Result<T, KernelError>;

pub(crate) fn zero(value: &Value) -> Result<Value> {
    match value {
        Value::Int(_) => Ok(Value::Int(0)),
        Value::Float(_) => Ok(Value::Float(Default::default())),
        Value::Decimal(_) => Ok(Value::Decimal(Decimal40 {
            coeff: 0.into(),
            scale: 0,
        })),
        Value::Rational(_) => Ok(Value::Rational(Default::default())),
        _ => Err(invalid("expected numeric graph score")),
    }
}

pub(crate) fn same_domain(a: &Value, b: &Value) -> Result<()> {
    if std::mem::discriminant(a) != std::mem::discriminant(b) {
        return Err(invalid("incompatible graph value domains"));
    }
    Ok(())
}

// Local limits apply to this invocation's work. The shared meter may already
// contain charges from earlier operators in the same query.
fn capped(m: &BudgetMeter, cap: BudgetLimit) -> BudgetLimit {
    let outer = m.limit;
    BudgetLimit {
        max_vm_ops: outer
            .max_vm_ops
            .min(m.vm_ops.saturating_add(cap.max_vm_ops)),
        max_scans: outer.max_scans.min(m.scans.saturating_add(cap.max_scans)),
        max_hops: outer.max_hops.min(cap.max_hops),
        max_frontier: outer.max_frontier.min(cap.max_frontier),
        max_nodes: outer.max_nodes.min(m.nodes.saturating_add(cap.max_nodes)),
        max_steps: outer.max_steps.min(m.steps.saturating_add(cap.max_steps)),
        max_bytes: outer.max_bytes.min(m.bytes.saturating_add(cap.max_bytes)),
    }
}

pub(crate) fn run(
    spec: &GraphOpSpec,
    seeds: &[Seed],
    view: &dyn GraphView,
    packs: &CompiledPackSet,
    tracker: &mut ReadTracker,
    meter: &mut BudgetMeter,
) -> Result<ComputeResult> {
    use GraphOpSpec::*;
    let outer = meter.limit;
    if let ShortestPath { budget, .. } | Propagate { budget, .. } | Traverse { budget, .. } = spec {
        meter.limit = capped(meter, *budget);
    }
    let (direction, filter, guard) = match spec {
        Neighbors {
            direction,
            edge_filter,
            edge_guard,
            ..
        }
        | Aggregate {
            direction,
            edge_filter,
            edge_guard,
            ..
        }
        | ShortestPath {
            direction,
            edge_filter,
            edge_guard,
            ..
        }
        | Propagate {
            direction,
            edge_filter,
            edge_guard,
            ..
        }
        | Traverse {
            direction,
            edge_filter,
            edge_guard,
            ..
        } => (*direction, edge_filter, *edge_guard),
    };
    let mut cx = Execution {
        view,
        packs,
        tracker: RefCell::new(tracker),
        meter,
        direction,
        filter,
        guard,
        visited: BTreeSet::new(),
        items: Vec::new(),
        pending: BTreeSet::new(),
        truncated: None,
    };
    let mut seeds: Vec<_> = seeds.iter().collect();
    seeds.sort_unstable();
    let status = match spec {
        Neighbors {
            node_filter, limit, ..
        } => cx.neighbors(&seeds, *node_filter, *limit),
        Aggregate {
            value_expr,
            reducer,
            limit,
            ..
        } => cx.aggregate(&seeds, *value_expr, *reducer, *limit),
        ShortestPath {
            cost_expr,
            target_filter,
            max_cost,
            ..
        } => cx.shortest_path(&seeds, *cost_expr, *target_filter, max_cost.as_ref()),
        Propagate {
            hop_step,
            threshold,
            merge,
            cycle,
            ..
        } => cx.propagate(&seeds, *hop_step, threshold, *merge, *cycle),
        Traverse {
            node_filter,
            overlay_ref_comp,
            max_depth,
            ..
        } => cx.traverse(&seeds, *node_filter, overlay_ref_comp.as_ref(), *max_depth),
    };
    cx.meter.limit = outer;
    if cx.truncated.is_none() {
        status?;
    }
    cx.items.sort_unstable_by(|a, b| {
        (&a.entity, a.depth, &a.via_edge, &a.score).cmp(&(
            &b.entity,
            b.depth,
            &b.via_edge,
            &b.score,
        ))
    });
    Ok(ComputeResult {
        items: cx.items,
        complete: cx.truncated.is_none() && cx.pending.is_empty(),
        truncated_by: cx.truncated,
        pending_overlay_refs: cx.pending.into_iter().collect(),
    })
}

pub(crate) struct Execution<'a> {
    view: &'a dyn GraphView,
    packs: &'a CompiledPackSet,
    tracker: RefCell<&'a mut ReadTracker>,
    meter: &'a mut BudgetMeter,
    direction: Direction,
    filter: &'a EdgeFilter,
    guard: Option<ExprPlanId>,
    visited: BTreeSet<EntityRef>,
    pub(crate) items: Vec<ComputeHit>,
    pub(crate) pending: BTreeSet<String>,
    truncated: Option<BudgetKind>,
}

/// Canonical payload, plus the depth and two presence tags.
fn byte_len(hit: &ComputeHit) -> usize {
    let ref_len = |r: &EntityRef| Value::Ref(r.clone()).canonical_bytes().len();
    6 + ref_len(&hit.entity)
        + hit.via_edge.as_ref().map_or(0, ref_len)
        + hit.score.as_ref().map_or(0, |v| v.canonical_bytes().len())
}

impl Execution<'_> {
    pub(crate) fn emit(&mut self, hit: ComputeHit) -> Result<()> {
        self.charge(BudgetKind::Bytes, byte_len(&hit) as u64)?;
        self.items.push(hit);
        Ok(())
    }

    pub(crate) fn replace(&mut self, index: usize, hit: ComputeHit) -> Result<()> {
        let growth = byte_len(&hit).saturating_sub(byte_len(&self.items[index]));
        self.charge(BudgetKind::Bytes, growth as u64)?;
        self.items[index] = hit;
        Ok(())
    }

    pub(crate) fn check_hop(&mut self, previous: u32) -> Result<()> {
        self.charge(BudgetKind::Hops, u64::from(previous) + 1)
    }

    pub(crate) fn charge(&mut self, kind: BudgetKind, amount: u64) -> Result<()> {
        self.meter
            .charge(kind, amount)
            .inspect_err(|_| self.truncated = Some(kind))
    }

    pub(crate) fn seed(&mut self, node: &EntityRef) -> Result<bool> {
        if self.view.node(node.clone())?.is_none() {
            return Ok(false);
        }
        self.visit(node)?;
        Ok(true)
    }

    pub(crate) fn visit(&mut self, node: &EntityRef) -> Result<()> {
        if self.visited.insert(node.clone()) {
            self.charge(BudgetKind::Nodes, 1)?;
            self.tracker.get_mut().entities.insert((node.clone(), None));
        }
        Ok(())
    }

    pub(crate) fn has_visited(&self, node: &EntityRef) -> bool {
        self.visited.contains(node)
    }

    pub(crate) fn component(&self, id: &EntityRef, comp: CompTypeId) -> Result<Option<Value>> {
        self.tracker
            .borrow_mut()
            .entities
            .insert((id.clone(), Some(comp)));
        self.view.component(id.clone(), comp)
    }

    /// Sort the view's own buffer before charging candidates so that even a
    /// truncated prefix and its read set are independent of insertion order.
    pub(crate) fn edges(
        &mut self,
        node: &EntityRef,
    ) -> Result<impl Iterator<Item = (EntityRef, EntityRef)>> {
        self.charge(BudgetKind::Steps, 1)?;
        self.tracker.get_mut().adj_scans.insert((
            node.clone(),
            self.direction,
            self.filter.primary_comp,
        ));
        let mut edges = self.view.edges(node.clone(), self.direction, self.filter)?;
        edges.retain_mut(|e| {
            if e.dst == *node && self.direction != Direction::Outgoing {
                std::mem::swap(&mut e.src, &mut e.dst);
            } else if e.src != *node || self.direction == Direction::Incoming {
                return false;
            }
            let bits = e.comp_bitset;
            // Overflow component IDs are handled by the view's primary bucket.
            self.filter
                .primary_comp
                .is_none_or(|id| id.0 >= 128 || bits.contains(id))
                && bits.contains_all(self.filter.required_all)
                && self
                    .filter
                    .required_any
                    .is_none_or(|mask| bits.intersects(mask))
        });
        edges.sort_unstable_by(|a, b| (&a.dst, &a.edge).cmp(&(&b.dst, &b.edge)));
        // Both directions can return the same self-loop twice. Parallel edges
        // have distinct logical IDs and must survive.
        edges.dedup_by(|a, b| a.edge == b.edge);
        Ok(edges.into_iter().map(|e| (e.dst, e.edge)))
    }

    pub(crate) fn allows(
        &mut self,
        node: &EntityRef,
        edge: &EntityRef,
        acc: Option<&Value>,
    ) -> Result<bool> {
        self.charge(BudgetKind::Scans, 1)?;
        self.tracker.get_mut().entities.insert((edge.clone(), None));
        self.test(self.guard, node, Some(edge), acc)
    }

    pub(crate) fn test(
        &mut self,
        plan: Option<ExprPlanId>,
        node: &EntityRef,
        edge: Option<&EntityRef>,
        acc: Option<&Value>,
    ) -> Result<bool> {
        let Some(id) = plan else { return Ok(true) };
        match self.eval(id, node, edge, acc)? {
            Value::Bool(b) => Ok(b),
            _ => Err(invalid("graph predicate must return a boolean")),
        }
    }

    pub(crate) fn eval(
        &mut self,
        id: ExprPlanId,
        node: &EntityRef,
        edge: Option<&EntityRef>,
        acc: Option<&Value>,
    ) -> Result<Value> {
        let plan = self
            .packs
            .expr_plans
            .get(id as usize)
            .ok_or_else(|| invalid("unknown graph expression plan"))?;
        let frame = Frame {
            node,
            edge,
            acc,
            view: self.view,
            tracker: &self.tracker,
        };
        ScalarVm::eval(plan, &frame, self.meter).inspect_err(|err| {
            if err.code == ErrorCode::BudgetExceeded {
                self.truncated = Some(BudgetKind::VmOps);
            }
        })
    }
}

struct Frame<'a, 't> {
    node: &'a EntityRef,
    edge: Option<&'a EntityRef>,
    acc: Option<&'a Value>,
    view: &'a dyn GraphView,
    tracker: &'a RefCell<&'t mut ReadTracker>,
}

impl Frame<'_, '_> {
    fn read(&self, id: EntityRef, comp: CompTypeId) -> Result<Option<Value>> {
        self.tracker
            .borrow_mut()
            .entities
            .insert((id.clone(), Some(comp)));
        self.view.component(id, comp)
    }
}

impl EvalContext for Frame<'_, '_> {
    fn param(&self, _: u16) -> Option<&Value> {
        None
    }
    fn event_field(&self, _: u16) -> Option<&Value> {
        None
    }
    fn current_node(&self) -> Option<EntityRef> {
        Some(self.node.clone())
    }
    fn current_edge(&self) -> Option<EntityRef> {
        self.edge.cloned()
    }
    fn accumulator(&self) -> Option<&Value> {
        self.acc
    }
    fn has_comp(&self, target: EntityRef, comp: CompTypeId) -> Result<bool> {
        Ok(self.read(target, comp)?.is_some())
    }
    fn get_field(&self, target: EntityRef, comp: CompTypeId, field: &str) -> Result<Value> {
        match self.read(target, comp)? {
            Some(Value::Map(mut fields)) => Ok(fields.remove(field).unwrap_or(Value::Null)),
            None => Ok(Value::Null),
            _ => Err(invalid("expected component field map")),
        }
    }
}
