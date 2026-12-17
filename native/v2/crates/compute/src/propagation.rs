use std::collections::{BTreeMap, BTreeSet};

use meanwhile_blueprint::{CyclePolicy, ExprPlanId, PropagateMerge};
use meanwhile_model::{BudgetKind, EntityRef, Value};

use crate::execution::{same_domain, zero, Execution, Result, Seed};
use crate::ComputeHit;

#[derive(Eq, PartialEq, Ord, PartialOrd)]
struct Label {
    node: EntityRef,
    score: Value,
    via: Option<EntityRef>,
    seen: BTreeSet<EntityRef>,
}

fn passes(score: &Value, threshold: &Value, merge: PropagateMerge) -> Result<bool> {
    same_domain(score, threshold)?;
    Ok(match merge {
        PropagateMerge::MinCost => score <= threshold,
        PropagateMerge::MaxStrength | PropagateMerge::MultiLabel => score >= threshold,
    })
}

impl Execution<'_> {
    pub(crate) fn propagate(
        &mut self,
        seeds: &[&Seed],
        hop_step: ExprPlanId,
        threshold: &Value,
        merge: PropagateMerge,
        cycle: CyclePolicy,
    ) -> Result<()> {
        let base = zero(threshold)?;
        let mut wave = BTreeSet::new();
        for (node, initial) in seeds {
            if !self.seed(node)? {
                continue;
            }
            let score = initial.as_ref().unwrap_or(&base);
            if !passes(score, threshold, merge)? {
                continue;
            }
            let mut seen = BTreeSet::new();
            if cycle == CyclePolicy::NoRevisitNode {
                seen.insert(node.clone());
            }
            if wave.insert(Label {
                node: node.clone(),
                score: score.clone(),
                via: None,
                seen,
            }) {
                self.charge(BudgetKind::Frontier, wave.len() as u64)?;
            }
        }

        let mut best = BTreeMap::new();
        let mut depth = 0;
        while !wave.is_empty() {
            // Merge only the reported hits. A weaker arrival can have a different
            // legal suffix or win on a later, non-monotone VM transformation.
            self.report_wave(&wave, depth, merge, &mut best)?;
            let mut next = BTreeSet::new();
            for label in wave {
                for (node, edge) in self.edges(&label.node)? {
                    if !self.allows(&node, &edge, Some(&label.score))? {
                        continue;
                    }
                    let key = match cycle {
                        CyclePolicy::NoRevisitNode => Some(&node),
                        CyclePolicy::NoRevisitEdge => Some(&edge),
                        CyclePolicy::AllowBounded => None,
                    };
                    if key.is_some_and(|id| label.seen.contains(id)) {
                        continue;
                    }
                    // Each hop consumes the previous VM result, including its
                    // exact-domain rounding, before thresholding and expansion.
                    let score = self.eval(hop_step, &node, Some(&edge), Some(&label.score))?;
                    if !passes(&score, threshold, merge)? {
                        continue;
                    }
                    self.check_hop(depth)?;
                    let mut seen = label.seen.clone();
                    if let Some(id) = key {
                        seen.insert(id.clone());
                    }
                    self.visit(&node)?;
                    if next.insert(Label {
                        node,
                        score,
                        via: Some(edge),
                        seen,
                    }) {
                        self.charge(BudgetKind::Frontier, next.len() as u64)?;
                    }
                }
            }
            if next.is_empty() {
                break;
            }
            depth += 1; // checked against the hop limit before insertion
            wave = next;
        }
        Ok(())
    }

    fn report_wave(
        &mut self,
        wave: &BTreeSet<Label>,
        depth: u32,
        merge: PropagateMerge,
        best: &mut BTreeMap<EntityRef, usize>,
    ) -> Result<()> {
        for label in wave {
            let hit = ComputeHit {
                entity: label.node.clone(),
                score: Some(label.score.clone()),
                depth,
                via_edge: label.via.clone(),
            };
            if merge == PropagateMerge::MultiLabel {
                // Different histories can produce the same public hit.
                if self.items.last() != Some(&hit) {
                    self.emit(hit)?;
                }
            } else if let Some(&index) = best.get(&label.node) {
                let old = &self.items[index];
                let improves = match merge {
                    PropagateMerge::MinCost => hit.score < old.score,
                    _ => hit.score > old.score,
                };
                if improves {
                    self.replace(index, hit)?;
                }
            } else {
                best.insert(label.node.clone(), self.items.len());
                self.emit(hit)?;
            }
        }
        Ok(())
    }
}
