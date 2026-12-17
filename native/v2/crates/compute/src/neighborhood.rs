use meanwhile_blueprint::{AggregateKind, ExprPlanId};
use meanwhile_model::{BudgetKind, Value};
use meanwhile_vm::add;

use crate::execution::{same_domain, zero, Execution, Result, Seed};
use crate::{invalid, ComputeHit};

impl Execution<'_> {
    pub(crate) fn neighbors(
        &mut self,
        seeds: &[&Seed],
        filter: Option<ExprPlanId>,
        limit: u32,
    ) -> Result<()> {
        for (seed, acc) in seeds {
            if self.items.len() >= limit as usize {
                break;
            }
            if !self.seed(seed)? {
                continue;
            }
            for (node, edge) in self.edges(seed)? {
                if !self.allows(&node, &edge, acc.as_ref())?
                    || !self.test(filter, &node, Some(&edge), acc.as_ref())?
                {
                    continue;
                }
                self.charge(BudgetKind::Hops, 1)?;
                self.visit(&node)?;
                self.emit(ComputeHit {
                    entity: node,
                    depth: 1,
                    via_edge: Some(edge),
                    score: None,
                })?;
                if self.items.len() == limit as usize {
                    break;
                }
            }
        }
        Ok(())
    }

    pub(crate) fn aggregate(
        &mut self,
        seeds: &[&Seed],
        expr: ExprPlanId,
        kind: AggregateKind,
        limit: u32,
    ) -> Result<()> {
        use AggregateKind::*;
        for (seed, acc) in seeds {
            if !self.seed(seed)? {
                continue;
            }
            let mut count = 0;
            let mut score = match kind {
                Count => Value::Int(0),
                Any | Exists => Value::Bool(false),
                All => Value::Bool(true),
                Sum | Min | Max => Value::Null,
            };
            if limit > 0 {
                for (node, edge) in self.edges(seed)? {
                    if !self.allows(&node, &edge, acc.as_ref())? {
                        continue;
                    }
                    self.charge(BudgetKind::Hops, 1)?;
                    self.visit(&node)?;
                    let value = self.eval(expr, &node, Some(&edge), acc.as_ref())?;
                    count += 1;
                    score = match kind {
                        Count => Value::Int(i64::from(count)),
                        Exists => Value::Bool(true),
                        Any | All if matches!(value, Value::Bool(_)) => value,
                        Any | All => return Err(invalid("boolean reducer requires boolean input")),
                        Sum if count == 1 => {
                            zero(&value)?;
                            value
                        }
                        Sum => add(&score, &value)?,
                        Min | Max if count == 1 => value,
                        Min | Max => {
                            same_domain(&score, &value)?;
                            if kind == Min {
                                score.min(value)
                            } else {
                                score.max(value)
                            }
                        }
                    };
                    if count == limit
                        || matches!(
                            (kind, &score),
                            (Exists, _) | (Any, Value::Bool(true)) | (All, Value::Bool(false))
                        )
                    {
                        break;
                    }
                }
            }
            if kind == Sum && count == 0 {
                score = Value::Int(0);
            }
            self.emit(ComputeHit {
                entity: seed.clone(),
                depth: 0,
                via_edge: None,
                score: Some(score),
            })?;
        }
        Ok(())
    }
}
