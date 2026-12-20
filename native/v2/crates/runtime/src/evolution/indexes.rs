//! Index filters are compiler-checked to read only their own target. Evaluate
//! them on the post-migration fields, without reopening the source graph.
use super::*;
use crate::pipeline::search_document;
use meanwhile_blueprint::{CompiledIndexSpec, ExprOp, SlotRef};
use meanwhile_vm::ScalarVm;
use std::mem::discriminant;

// ExprPlan has no structural equality. Compare the expanded instructions,
// including resolved fields, literal values, and jump destinations. Only
// self/current slots are legal in an index. Unknown operands force a rebuild.
fn same_op(a: &ExprOp, b: &ExprOp) -> bool {
    use ExprOp::*;
    if discriminant(a) != discriminant(b) {
        return false;
    }
    let registers = |op: &ExprOp| match op {
        Add(d, l, r)
        | Sub(d, l, r)
        | Mul(d, l, r)
        | Div(d, l, r)
        | Mod(d, l, r)
        | Neg(d, l, r)
        | Eq(d, l, r)
        | Ne(d, l, r)
        | Lt(d, l, r)
        | Le(d, l, r)
        | Gt(d, l, r)
        | Ge(d, l, r) => Some((d.0, l.0, r.0)),
        _ => None,
    };
    match (a, b) {
        (LoadConst(d, v), LoadConst(e, w)) => d.0 == e.0 && v == w,
        (LoadSlot(d, s), LoadSlot(e, t)) => {
            d.0 == e.0
                && discriminant(s) == discriminant(t)
                && matches!(
                    s,
                    SlotRef::SelfEntity | SlotRef::CurrentNode | SlotRef::CurrentEdge
                )
        }
        (HasComp(d, l, c), HasComp(e, r, k)) => (d.0, l.0, c) == (e.0, r.0, k),
        (GetField(d, l, c, i), GetField(e, r, k, j))
        | (GetEnumField(d, l, c, i), GetEnumField(e, r, k, j)) => {
            (d.0, l.0, c, i) == (e.0, r.0, k, j)
        }
        (EnumLiteral(d, c, i, s), EnumLiteral(e, k, j, t)) => (d.0, c, i, s) == (e.0, k, j, t),
        (Not(d, l), Not(e, r)) => (d.0, l.0) == (e.0, r.0),
        (JumpIfFalse(l, i), JumpIfFalse(r, j)) | (JumpIfTrue(l, i), JumpIfTrue(r, j)) => {
            (l.0, i) == (r.0, j)
        }
        (Jump(i), Jump(j)) => i == j,
        (CallBuiltin(d, f, l), CallBuiltin(e, g, r)) => {
            d.0 == e.0
                && discriminant(f) == discriminant(g)
                && l.iter().map(|x| x.0).eq(r.iter().map(|x| x.0))
        }
        (Return(l), Return(r)) => l.0 == r.0,
        _ => registers(a).is_some() && registers(a) == registers(b),
    }
}

fn same_filter(
    a: &CompiledPackSet,
    x: &CompiledIndexSpec,
    b: &CompiledPackSet,
    y: &CompiledIndexSpec,
) -> bool {
    match (x.filter_expr, y.filter_expr) {
        (None, None) => true,
        (Some(i), Some(j)) => {
            let a = &a.expr_plans[i as usize];
            let b = &b.expr_plans[j as usize];
            a.fields == b.fields
                && a.max_ops == b.max_ops
                && a.ops.len() == b.ops.len()
                && a.ops.iter().zip(&b.ops).all(|(x, y)| same_op(x, y))
        }
        _ => false,
    }
}

pub(super) fn rebuild(before: &CompiledPackSet, after: &CompiledPackSet) -> bool {
    before.indexes.iter().any(|(name, old)| {
        after.indexes.get(name).is_none_or(|new| {
            old.target_component != new.target_component
                || old.order_by != new.order_by
                || !same_filter(before, old, after, new)
        })
    }) || before.search_indexes.iter().any(|(name, old)| {
        after.search_indexes.get(name).is_none_or(|new| {
            old.target_component != new.target_component
                || old.fields != new.fields
                || old.analyzers != new.analyzers
                || old.scope_partitioned != new.scope_partitioned
        })
    }) || after.indexes.iter().any(|(name, spec)| {
        !before.indexes.contains_key(name)
            && before.comp_schemas.contains_key(&spec.target_component)
    }) || after.search_indexes.iter().any(|(name, spec)| {
        !before.search_indexes.contains_key(name)
            && before.comp_schemas.contains_key(&spec.target_component)
    })
}

impl Prepared {
    pub(super) fn index_component(
        &mut self,
        after: &CompiledPackSet,
        revision: Revision,
        entity: &EntityRef,
        comp: CompTypeId,
        fields: &Fields,
        budget: &mut BudgetMeter,
    ) -> ResultOf<()> {
        let EntityRef::Persistent { scope, .. } = entity else {
            return Err(denied());
        };
        let mut emit =
            |name: &str, row: Option<(&str, Value)>, budget: &mut BudgetMeter| -> ResultOf<()> {
                let mut payload = Fields::from([("index".into(), Value::Str(name.into()))]);
                let kind = if let Some((key, value)) = row {
                    payload.insert(key.into(), value);
                    "index_upsert"
                } else {
                    "index_tombstone"
                };
                let payload = Value::Map(payload);
                charge_value(budget, &payload)?;
                budget.charge(BudgetKind::Bytes, entity_bytes(entity) + 64)?;
                self.rows.push(OutboxEntry {
                    outbox_seq: 0,
                    revision,
                    scope: scope.clone(),
                    kind: kind.into(),
                    entity: Some(entity.clone()),
                    payload,
                });
                Ok(())
            };
        budget.charge(
            BudgetKind::Scans,
            (after.indexes.len() + after.search_indexes.len()) as u64,
        )?;
        for (name, spec) in &after.indexes {
            if spec.target_component != comp {
                continue;
            }
            budget.charge(BudgetKind::Steps, 1)?;
            if let Some(id) = spec.filter_expr {
                let frame = execute::Frame::index(entity, comp, fields);
                if ScalarVm::eval(&after.expr_plans[id as usize], &frame, budget)?
                    != Value::Bool(true)
                {
                    emit(name, None, budget)?;
                    continue;
                }
            }
            let key = spec
                .order_by
                .iter()
                .filter(|k| *k != "entity_id")
                .map(|k| {
                    fields
                        .get(k)
                        .cloned()
                        .ok_or_else(|| invalid("missing order field"))
                })
                .collect::<ResultOf<_>>()?;
            emit(name, Some(("key", Value::List(key))), budget)?;
        }
        for (name, spec) in &after.search_indexes {
            if spec.target_component != comp {
                continue;
            }
            budget.charge(BudgetKind::Steps, 1)?;
            emit(name, Some(search_document(spec, fields)), budget)?;
        }
        Ok(())
    }
}
