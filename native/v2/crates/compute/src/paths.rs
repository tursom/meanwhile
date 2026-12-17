use std::collections::{BTreeMap, BTreeSet};

use meanwhile_blueprint::ExprPlanId;
use meanwhile_model::{BudgetKind, EntityRef, Value};
use meanwhile_vm::add;

use crate::execution::{same_domain, zero, Execution, Result, Seed};
use crate::{invalid, ComputeHit};

// An unscored seed is zero even before the first edge reveals the numeric
// domain. All other distances are checked to be in one non-negative domain.
#[derive(Clone, Eq, PartialEq, Ord, PartialOrd)]
struct Distance {
    cost: Option<Value>,
    depth: u32,
    via: Option<EntityRef>,
}

#[derive(Default)]
struct Queue {
    best: BTreeMap<EntityRef, Distance>,
    open: BTreeSet<(Distance, EntityRef)>,
}

impl Queue {
    fn relax(&mut self, cx: &mut Execution<'_>, node: EntityRef, distance: Distance) -> Result<()> {
        if let Some(old) = self.best.get(&node) {
            if old <= &distance {
                return Ok(());
            }
            // Decrease-key keeps obsolete entries out of the frontier budget.
            self.open.remove(&(old.clone(), node.clone()));
        }
        cx.charge(BudgetKind::Hops, distance.depth.into())?;
        cx.charge(BudgetKind::Frontier, self.open.len() as u64 + 1)?;
        cx.visit(&node)?;
        self.best.insert(node.clone(), distance.clone());
        self.open.insert((distance, node));
        Ok(())
    }
}

impl Execution<'_> {
    pub(crate) fn shortest_path(
        &mut self,
        seeds: &[&Seed],
        cost_expr: ExprPlanId,
        target: Option<ExprPlanId>,
        max_cost: Option<&Value>,
    ) -> Result<()> {
        let mut queue = Queue::default();
        let mut origin = max_cost.map(zero).transpose()?;
        for (seed, initial) in seeds {
            if !self.seed(seed)? {
                continue;
            }
            if let Some(cost) = initial {
                let base = origin.get_or_insert(zero(cost)?);
                same_domain(base, cost)?;
                if cost < base {
                    return Err(invalid("negative initial distance"));
                }
                if max_cost.is_some_and(|max| cost > max) {
                    continue;
                }
            }
            queue.relax(
                self,
                seed.clone(),
                Distance {
                    cost: initial.clone(),
                    depth: 0,
                    via: None,
                },
            )?;
        }
        while let Some((distance, node)) = queue.open.pop_first() {
            let cost = distance
                .cost
                .as_ref()
                .or(origin.as_ref())
                .cloned()
                .unwrap_or(Value::Int(0));
            if max_cost.is_some_and(|max| &cost > max) {
                continue;
            }
            // Only settled answers are exposed, including on early truncation.
            // A non-target can still be a necessary intermediate vertex.
            if self.test(target, &node, distance.via.as_ref(), Some(&cost))? {
                self.emit(ComputeHit {
                    entity: node.clone(),
                    score: Some(cost.clone()),
                    depth: distance.depth,
                    via_edge: distance.via,
                })?;
            }
            for (peer, edge) in self.edges(&node)? {
                if !self.allows(&peer, &edge, Some(&cost))? {
                    continue;
                }
                let weight = self.eval(cost_expr, &peer, Some(&edge), Some(&cost))?;
                let base = origin.get_or_insert(zero(&weight)?);
                same_domain(base, &weight)?;
                if &weight < base {
                    return Err(invalid("negative edge cost"));
                }
                let total = add(distance.cost.as_ref().unwrap_or(base), &weight)?;
                if max_cost.is_some_and(|max| &total > max) {
                    continue;
                }
                let depth = distance
                    .depth
                    .checked_add(1)
                    .ok_or_else(|| invalid("distance depth overflow"))?;
                queue.relax(
                    self,
                    peer,
                    Distance {
                        cost: Some(total),
                        depth,
                        via: Some(edge),
                    },
                )?;
            }
        }
        Ok(())
    }
}
