#![forbid(unsafe_code)]

//! Register-based, read-only expression evaluation. Plans are shared across
//! calls, while registers and the plan's instruction allowance are per call.

mod builtin;
mod decimal;
mod draw;
mod numeric;

use meanwhile_blueprint::{ExprOp, ExprPlan, Reg, SlotRef};
use meanwhile_model::{
    BudgetKind, BudgetMeter, CompTypeId, EntityRef, ErrorCode, KernelError, Value,
};
use std::{borrow::Cow, cmp::Ordering};

pub use draw::{compete, draw};
pub use numeric::add;

pub trait EvalContext {
    fn param(&self, idx: u16) -> Option<&Value>;
    fn event_field(&self, idx: u16) -> Option<&Value>;
    fn current_node(&self) -> Option<EntityRef>;
    fn current_edge(&self) -> Option<EntityRef>;
    fn accumulator(&self) -> Option<&Value>;
    fn has_comp(&self, target: EntityRef, comp: CompTypeId) -> Result<bool, KernelError>;
    fn get_field(
        &self,
        target: EntityRef,
        comp: CompTypeId,
        field: &str,
    ) -> Result<Value, KernelError>;
}

fn invalid(message: &str) -> KernelError {
    KernelError::new(ErrorCode::SchemaInvalid, message)
}

fn slot(ctx: &dyn EvalContext, source: SlotRef) -> Cow<'_, Value> {
    use SlotRef::*;
    let value = match source {
        Param(i) => ctx.param(i),
        Local(i) => ctx.param(i.into()),
        EventField(i) => ctx.event_field(i),
        Accumulator => ctx.accumulator(),
        SelfEntity | CurrentNode => {
            return Cow::Owned(ctx.current_node().map_or(Value::Null, Value::Ref))
        }
        CurrentEdge => return Cow::Owned(ctx.current_edge().map_or(Value::Null, Value::Ref)),
    };
    Cow::Borrowed(value.unwrap_or(&Value::Null))
}

fn boolean(value: &Value) -> Result<bool, KernelError> {
    match value {
        Value::Bool(b) => Ok(*b),
        _ => Err(invalid("expected boolean")),
    }
}

fn entity(value: &Value) -> Result<EntityRef, KernelError> {
    match value {
        Value::Ref(target) => Ok(target.clone()),
        _ => Err(invalid("expected entity reference")),
    }
}

// Value's cross-variant order is for storage. Expressions compare within a domain.
fn compare(a: &Value, b: &Value) -> Result<Ordering, KernelError> {
    if std::mem::discriminant(a) != std::mem::discriminant(b) || matches!(a, Value::Null) {
        return Err(invalid("incompatible comparison operands"));
    }
    Ok(a.cmp(b))
}

fn equal(a: &Value, b: &Value) -> Result<bool, KernelError> {
    if matches!(a, Value::Null) || matches!(b, Value::Null) {
        return Ok(a == b);
    }
    Ok(compare(a, b)?.is_eq())
}

const REGISTERS: usize = 64;

fn index(reg: Reg) -> Result<usize, KernelError> {
    let i = usize::from(reg.0);
    if i >= REGISTERS {
        return Err(invalid("register out of bounds"));
    }
    Ok(i)
}

pub struct ScalarVm;

impl ScalarVm {
    /// Missing context slots load as `Null`. Reading an unwritten register is
    /// a plan error. Only executed instructions (including `Return`) are billed.
    pub fn eval(
        plan: &ExprPlan,
        ctx: &dyn EvalContext,
        budget: &mut BudgetMeter,
    ) -> Result<Value, KernelError> {
        use ExprOp::*;
        let mut regs: [Option<Cow<'_, Value>>; REGISTERS] = std::array::from_fn(|_| None);
        let mut pc = 0;
        let mut remaining = plan.max_ops;
        while let Some(op) = plan.ops.get(pc) {
            remaining = remaining.checked_sub(1).ok_or_else(|| {
                KernelError::new(ErrorCode::BudgetExceeded, "expression max_ops exceeded")
            })?;
            budget.charge(BudgetKind::VmOps, 1)?;

            let read = |reg| {
                regs[index(reg)?]
                    .as_deref()
                    .ok_or_else(|| invalid("uninitialized register"))
            };
            let jump = |target: u16| {
                let target = usize::from(target);
                if target <= pc || target >= plan.ops.len() {
                    return Err(invalid("expected forward jump to an instruction"));
                }
                Ok(target)
            };
            let (dst, value) = match *op {
                Jump(target) => {
                    pc = jump(target)?;
                    continue;
                }
                JumpIfFalse(r, target) | JumpIfTrue(r, target) => {
                    let target = jump(target)?;
                    let take = boolean(read(r)?)? == matches!(op, JumpIfTrue(..));
                    pc = if take { target } else { pc + 1 };
                    continue;
                }
                Return(r) => {
                    return regs[index(r)?]
                        .take()
                        .map(Cow::into_owned)
                        .ok_or_else(|| invalid("uninitialized return register"));
                }
                LoadConst(d, ref v) => (d, Cow::Borrowed(v)),
                LoadSlot(d, s) => {
                    index(d)?;
                    (d, slot(ctx, s))
                }
                HasComp(d, r, comp) => {
                    index(d)?;
                    let has = ctx.has_comp(entity(read(r)?)?, comp)?;
                    (d, Cow::Owned(Value::Bool(has)))
                }
                GetField(d, r, comp, i) => {
                    index(d)?;
                    let field = plan
                        .fields
                        .get(usize::from(i))
                        .ok_or_else(|| invalid("unknown field index"))?;
                    (
                        d,
                        Cow::Owned(ctx.get_field(entity(read(r)?)?, comp, field)?),
                    )
                }
                Add(d, a, b) => (d, Cow::Owned(add(read(a)?, read(b)?)?)),
                Sub(d, a, b) => (d, Cow::Owned(numeric::sub(read(a)?, read(b)?)?)),
                Mul(d, a, b) => (d, Cow::Owned(numeric::mul(read(a)?, read(b)?)?)),
                Div(d, a, b) => (d, Cow::Owned(numeric::div(read(a)?, read(b)?)?)),
                Mod(d, a, b) => (d, Cow::Owned(numeric::rem(read(a)?, read(b)?)?)),
                Neg(d, src, padding) => {
                    index(padding)?;
                    (d, Cow::Owned(numeric::neg(read(src)?)?))
                }
                Eq(d, a, b) | Ne(d, a, b) => {
                    let eq = equal(read(a)?, read(b)?)?;
                    (d, Cow::Owned(Value::Bool(eq == matches!(op, Eq(..)))))
                }
                Lt(d, a, b) | Le(d, a, b) | Gt(d, a, b) | Ge(d, a, b) => {
                    let left = read(a)?;
                    if !matches!(
                        left,
                        Value::Int(_) | Value::Decimal(_) | Value::Rational(_) | Value::Str(_)
                    ) {
                        return Err(invalid("expected ordered scalar operands"));
                    }
                    let order = compare(left, read(b)?)?;
                    let result = match op {
                        Lt(..) => order.is_lt(),
                        Le(..) => order.is_le(),
                        Gt(..) => order.is_gt(),
                        _ => order.is_ge(),
                    };
                    (d, Cow::Owned(Value::Bool(result)))
                }
                Not(d, r) => (d, Cow::Owned(Value::Bool(!boolean(read(r)?)?))),
                CallBuiltin(d, f, ref args) => {
                    let values = args
                        .iter()
                        .copied()
                        .map(read)
                        .collect::<Result<Vec<_>, _>>()?;
                    (d, Cow::Owned(builtin::call(f, &values)?))
                }
            };
            numeric::validate(&value)?;
            regs[index(dst)?] = Some(value);
            pc += 1;
        }
        Err(invalid("expression ended without return"))
    }
}
