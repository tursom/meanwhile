use std::collections::BTreeMap;

use meanwhile_blueprint::ExprPlanId;
use meanwhile_model::{BudgetKind, CompTypeId, EntityRef, Value};

use crate::execution::{Execution, Result, Seed};
use crate::{invalid, ComputeHit};

impl Execution<'_> {
    pub(crate) fn traverse(
        &mut self,
        seeds: &[&Seed],
        filter: Option<ExprPlanId>,
        overlay: Option<&(CompTypeId, String)>,
        max_depth: u32,
    ) -> Result<()> {
        let mut wave = BTreeMap::new();
        for (seed, _) in seeds {
            if !self.has_visited(seed) && self.seed(seed)? {
                wave.insert(seed.clone(), None);
                self.charge(BudgetKind::Frontier, wave.len() as u64)?;
            }
        }
        for depth in 0..=max_depth {
            if wave.is_empty() {
                break;
            }
            for (node, via) in &wave {
                self.emit(ComputeHit {
                    entity: node.clone(),
                    depth,
                    score: None,
                    via_edge: via.clone(),
                })?;
                if let Some((comp, field)) = overlay {
                    self.overlay_refs(node, *comp, field)?;
                }
            }
            if depth == max_depth {
                break;
            }
            let mut next = BTreeMap::new();
            for node in wave.keys() {
                for (peer, edge) in self.edges(node)? {
                    if !self.allows(&peer, &edge, None)?
                        || self.has_visited(&peer)
                        || !self.test(filter, &peer, Some(&edge), None)?
                    {
                        continue;
                    }
                    self.check_hop(depth)?;
                    self.visit(&peer)?;
                    next.insert(peer, Some(edge));
                    self.charge(BudgetKind::Frontier, next.len() as u64)?;
                }
            }
            wave = next;
        }
        Ok(())
    }

    // GraphView exposes unresolved locators on the configured field. The
    // runtime owns resolution and can suppress already expanded references.
    fn overlay_refs(&mut self, node: &EntityRef, comp: CompTypeId, field: &str) -> Result<()> {
        let Some(component) = self.component(node, comp)? else {
            return Ok(());
        };
        let Value::Map(mut fields) = component else {
            return Err(invalid("expected overlay field map"));
        };
        match fields.remove(field) {
            None | Some(Value::Null) => Ok(()),
            Some(Value::List(values)) => values.into_iter().try_for_each(|v| self.pending_ref(v)),
            Some(value) => self.pending_ref(value),
        }
    }

    fn pending_ref(&mut self, value: Value) -> Result<()> {
        let Value::Str(key) = value else {
            return Err(invalid("expected string overlay reference"));
        };
        if !key.is_empty() && !self.pending.contains(&key) {
            self.charge(BudgetKind::Bytes, key.len() as u64)?;
            self.pending.insert(key);
        }
        Ok(())
    }
}
