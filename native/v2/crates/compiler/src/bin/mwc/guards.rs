//! Recognize a deliberately small subset of compiled expression plans. No MW
//! or blueprint expression text is parsed here. Anything else stays unknown.
use meanwhile_blueprint::{ExprOp, ExprOp::*, ExprPlan, Reg, SlotRef};
use meanwhile_model::{CompTypeId, Value};
use std::collections::BTreeSet;

pub(super) struct Field<'a> {
    pub component: CompTypeId,
    pub name: &'a str,
}

pub(super) fn literal(plan: &ExprPlan) -> Option<&str> {
    match plan.ops.as_slice() {
        [LoadConst(Reg(0), Value::Str(s)), Return(Reg(0))] => Some(s),
        _ => None,
    }
}

pub(super) fn binding(plan: &ExprPlan) -> Option<u16> {
    match plan.ops.as_slice() {
        [LoadSlot(Reg(0), SlotRef::Param(slot)), Return(Reg(0))] => Some(*slot),
        _ => None,
    }
}

// None is unconstrained (e.g. a permission check); Some(empty) is a
// contradiction. Never turn an unknown OR arm into a required equality.
type Sources<'a> = Option<BTreeSet<&'a str>>;

fn intersect<'a>(left: Sources<'a>, right: Sources<'a>) -> Sources<'a> {
    match (left, right) {
        (Some(mut a), Some(b)) => {
            a.retain(|s| b.contains(s));
            Some(a)
        }
        (a, b) => a.or(b),
    }
}

impl Field<'_> {
    pub fn reads(&self, plan: &ExprPlan) -> bool {
        self.reads_in(plan, &plan.ops)
    }

    fn reads_in(&self, plan: &ExprPlan, ops: &[ExprOp]) -> bool {
        ops.iter().any(|op| match op {
            GetField(_, _, id, i) | GetEnumField(_, _, id, i) => {
                *id == self.component && plan.fields[*i as usize] == self.name
            }
            _ => false,
        })
    }

    pub fn sources<'a>(
        &self,
        slot: u16,
        guards: impl IntoIterator<Item = &'a ExprPlan>,
    ) -> Result<BTreeSet<&'a str>, &'static str> {
        let mut sources = None;
        for guard in guards {
            if self.reads(guard) {
                let end = guard.ops.len() - 1; // exclude Return
                let set = self.constraint(guard, slot, 0, end, 0)?;
                sources = intersect(sources, set);
            }
        }
        match sources {
            None => Err("no_same_binding_source"),
            Some(s) if s.is_empty() => Err("contradictory_sources"),
            Some(s) => Ok(s),
        }
    }

    // A short-circuit jump to this expression's end divides it into operands
    // sharing register zero. Bound recursion even on very long flat chains.
    fn constraint<'a>(
        &self,
        plan: &'a ExprPlan,
        slot: u16,
        start: usize,
        end: usize,
        depth: usize,
    ) -> Result<Sources<'a>, &'static str> {
        if depth >= 96 {
            return Err("complex_guard");
        }
        let ops = &plan.ops[start..end];
        for (i, op) in ops.iter().enumerate() {
            let and = match op {
                JumpIfFalse(Reg(0), dest) if *dest as usize == end => true,
                JumpIfTrue(Reg(0), dest) if *dest as usize == end => false,
                _ => continue,
            };
            let lhs = self.constraint(plan, slot, start, start + i, depth + 1)?;
            let rhs = self.constraint(plan, slot, start + i + 1, end, depth + 1)?;
            return if and {
                Ok(intersect(lhs, rhs))
            } else {
                match (lhs, rhs) {
                    (Some(mut a), Some(b)) => {
                        a.extend(b);
                        Ok(Some(a))
                    }
                    (None, None) => Ok(None),
                    _ => Err("partial_source_or"),
                }
            };
        }
        let (receiver, component, field, value) = match ops {
            [LoadSlot(Reg(0), SlotRef::Param(r)), GetEnumField(Reg(0), Reg(0), c, f), EnumLiteral(Reg(1), _, _, s), Eq(Reg(0), Reg(0), Reg(1))]
            | [EnumLiteral(Reg(0), _, _, s), LoadSlot(Reg(1), SlotRef::Param(r)), GetEnumField(Reg(1), Reg(1), c, f), Eq(Reg(0), Reg(0), Reg(1))] => {
                (r, c, f, s)
            }
            [LoadSlot(Reg(0), SlotRef::Param(r)), GetField(Reg(0), Reg(0), c, f), LoadConst(Reg(1), Value::Str(s)), Eq(Reg(0), Reg(0), Reg(1))]
            | [LoadConst(Reg(0), Value::Str(s)), LoadSlot(Reg(1), SlotRef::Param(r)), GetField(Reg(1), Reg(1), c, f), Eq(Reg(0), Reg(0), Reg(1))] => {
                (r, c, f, s)
            }
            _ if self.reads_in(plan, ops) => return Err("complex_guard"),
            _ => return Ok(None),
        };
        Ok((*receiver == slot
            && *component == self.component
            && plan.fields[*field as usize] == self.name)
            .then(|| BTreeSet::from([value.as_str()])))
    }
}
