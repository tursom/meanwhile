#![forbid(unsafe_code)]

//! Register-based, read-only expression evaluation. Plans are shared across
//! calls, while registers and the plan's instruction allowance are per call.

mod builtin;
mod decimal;
mod draw;
mod math;
mod numeric;

use meanwhile_blueprint::{AggregateKind, ExprOp, ExprPlan, Reg, SlotRef};
use meanwhile_model::{
    BudgetKind, BudgetMeter, CompTypeId, Direction, EntityId, EntityRef, ErrorCode, KernelError,
    Value,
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
    /// Local contexts without a storage dictionary compare logical names.
    fn get_enum_field(
        &self,
        target: EntityRef,
        comp: CompTypeId,
        field: &str,
    ) -> Result<Value, KernelError> {
        self.get_field(target, comp, field)
    }
    fn enum_literal(
        &self,
        _comp: CompTypeId,
        _field: &str,
        member: &str,
    ) -> Result<Value, KernelError> {
        Ok(Value::Str(member.to_owned()))
    }
    /// Must authorize both endpoints as well as the edge itself.
    fn edge_endpoints(&self, _edge: EntityRef) -> Result<(EntityRef, EntityRef), KernelError> {
        Err(KernelError::new(
            ErrorCode::Unauthorized,
            "edge reads unavailable",
        ))
    }
    /// Test visible (edge, destination) pairs in deterministic order, including
    /// parallel edges. Stop on true or error; only a complete scan returns false.
    fn any_outgoing(
        &self,
        _source: EntityRef,
        _comp: CompTypeId,
        _test: &mut dyn FnMut(&EntityRef, &EntityRef) -> Result<bool, KernelError>,
    ) -> Result<bool, KernelError> {
        Err(KernelError::new(
            ErrorCode::Unauthorized,
            "edge scans unavailable",
        ))
    }
    /// Visit visible nodes with `comp`, or opposite endpoints per indexed
    /// `comp` edge. Return success only after exhaustion or requested stop.
    fn visit_collection(
        &self,
        _source: Option<(EntityRef, Direction)>,
        _comp: CompTypeId,
        _visit: &mut dyn FnMut(&EntityRef) -> Result<bool, KernelError>,
    ) -> Result<(), KernelError> {
        Err(KernelError::new(
            ErrorCode::Unauthorized,
            "collection reads unavailable",
        ))
    }
}

fn invalid(message: &str) -> KernelError {
    KernelError::new(ErrorCode::SchemaInvalid, message)
}

#[derive(Clone, Copy)]
enum Candidate<'a> {
    Edge(&'a EntityRef),
    Item(&'a EntityRef),
}

fn slot<'a>(
    ctx: &'a dyn EvalContext,
    source: SlotRef,
    candidate: Option<Candidate<'_>>,
) -> Cow<'a, Value> {
    use SlotRef::*;
    let value = match source {
        Param(i) => ctx.param(i),
        Local(i) => ctx.param(i.into()),
        EventField(i) => ctx.event_field(i),
        Accumulator => ctx.accumulator(),
        SelfEntity | CurrentNode => {
            return Cow::Owned(ctx.current_node().map_or(Value::Null, Value::Ref))
        }
        CurrentEdge => {
            let edge = match candidate {
                Some(Candidate::Edge(edge)) => Some(edge.clone()),
                _ => ctx.current_edge(),
            };
            return Cow::Owned(edge.map_or(Value::Null, Value::Ref));
        }
        CollectionItem => {
            return Cow::Owned(match candidate {
                Some(Candidate::Item(item)) => Value::Ref(item.clone()),
                _ => Value::Null,
            })
        }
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

fn node(value: &Value) -> Result<EntityRef, KernelError> {
    match entity(value)? {
        n @ (EntityRef::Persistent {
            id: EntityId::Node(_),
            ..
        }
        | EntityRef::Ephemeral {
            id: EntityId::Node(_),
            ..
        }) => Ok(n),
        _ => Err(invalid("expected node reference")),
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
        let mut regs = std::array::from_fn(|_| None);
        let mut remaining = plan.max_ops;
        Self::run(
            plan,
            ctx,
            budget,
            &mut regs,
            0..plan.ops.len(),
            None,
            &mut remaining,
        )
    }

    fn run<'a>(
        plan: &'a ExprPlan,
        ctx: &'a dyn EvalContext,
        budget: &mut BudgetMeter,
        regs: &mut [Option<Cow<'a, Value>>; REGISTERS],
        block: std::ops::Range<usize>,
        candidate: Option<Candidate<'_>>,
        remaining: &mut u32,
    ) -> Result<Value, KernelError> {
        use ExprOp::*;
        let mut pc = block.start;
        while pc < block.end {
            let op = &plan.ops[pc];
            *remaining = remaining.checked_sub(1).ok_or_else(|| {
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
                if target <= pc || target >= block.end {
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
                // 先读完全部源寄存器再覆盖 dst；复制值而不是把图中对象的可变引用带出帧。
                MakeRecord(d, ref entries) => {
                    let mut fields = std::collections::BTreeMap::new();
                    for (key, slot) in entries {
                        let value = read(*slot)?;
                        budget.charge(
                            BudgetKind::Bytes,
                            (key.len() + value.canonical_bytes().len()) as u64,
                        )?;
                        if fields.insert(key.clone(), value.clone()).is_some() {
                            return Err(invalid("duplicate record field"));
                        }
                    }
                    (d, Cow::Owned(Value::Map(fields)))
                }
                MakeList(d, ref slots) => {
                    let mut values = Vec::new();
                    for slot in slots {
                        let value = read(*slot)?;
                        budget.charge(BudgetKind::Bytes, value.canonical_bytes().len() as u64)?;
                        values.push(value.clone());
                    }
                    (d, Cow::Owned(Value::List(values)))
                }
                Member(d, r, ref key) => {
                    let Value::Map(fields) = read(r)? else {
                        return Err(invalid("expected record"));
                    };
                    let value = fields
                        .get(key)
                        .ok_or_else(|| invalid("missing record field"))?;
                    budget.charge(BudgetKind::Bytes, value.canonical_bytes().len() as u64)?;
                    (d, Cow::Owned(value.clone()))
                }
                MapGet(d, r, k) => {
                    // 键来自不可信输入，缺失时不要在错误中拼接键名。显式 Null 仍是合法值。
                    let (Value::Map(fields), Value::Str(key)) = (read(r)?, read(k)?) else {
                        return Err(invalid("expected map and string key"));
                    };
                    budget.charge(BudgetKind::Bytes, key.len() as u64)?;
                    let value = fields.get(key).ok_or_else(|| invalid("missing map key"))?;
                    budget.charge(BudgetKind::Bytes, value.canonical_bytes().len() as u64)?;
                    (d, Cow::Owned(value.clone()))
                }
                LoadSlot(d, s) => {
                    index(d)?;
                    (d, slot(ctx, s, candidate))
                }
                EdgeSource(d, r) | EdgeTarget(d, r) => {
                    index(d)?;
                    let (src, dst) = ctx.edge_endpoints(entity(read(r)?)?)?;
                    let endpoint = if matches!(op, EdgeSource(..)) {
                        src
                    } else {
                        dst
                    };
                    (d, Cow::Owned(Value::Ref(endpoint)))
                }
                EdgeExists(d, a, b, comp, resume) => {
                    let output = index(d)?;
                    let resume = jump(resume)?;
                    if candidate.is_some() || !matches!(plan.ops[resume - 1], Return(_)) {
                        return Err(invalid("invalid or nested edge filter"));
                    }
                    let source = node(read(a)?)?;
                    let target = node(read(b)?)?;
                    budget.charge(BudgetKind::Hops, 1)?;
                    budget.charge(BudgetKind::Steps, 1)?;
                    budget.charge(BudgetKind::Nodes, if source == target { 1 } else { 2 })?;
                    let allowance = *remaining;
                    let found = ctx.any_outgoing(source, comp, &mut |edge, dest| {
                        budget.charge(BudgetKind::Scans, 1)?;
                        if *dest != target {
                            return Ok(false);
                        }
                        // max_ops bounds a single pass, including the longest
                        // filter path. The request meter pays for every pass.
                        let mut left = allowance;
                        let result = Self::run(
                            plan,
                            ctx,
                            budget,
                            regs,
                            pc + 1..resume,
                            Some(Candidate::Edge(edge)),
                            &mut left,
                        )?;
                        *remaining = (*remaining).min(left);
                        boolean(&result)
                    })?;
                    regs[output] = Some(Cow::Owned(Value::Bool(found)));
                    pc = resume;
                    continue;
                }
                Collect {
                    dst,
                    source,
                    component,
                    reducer,
                    ref initial,
                    project,
                    resume,
                } => {
                    use AggregateKind::*;
                    let output = index(dst)?;
                    let resume = jump(resume)?;
                    let project = usize::from(project);
                    if candidate.is_some()
                        || project <= pc + 1
                        || project > resume
                        || !matches!(plan.ops[project - 1], Return(_))
                        || !matches!(plan.ops[resume - 1], Return(_))
                        || matches!(reducer, Count | Exists) != (project == resume)
                    {
                        return Err(invalid("invalid or nested collection block"));
                    }
                    let source = if let Some((seed, direction)) = source {
                        budget.charge(BudgetKind::Hops, 1)?;
                        Some((node(read(seed)?)?, direction))
                    } else {
                        None
                    };
                    let allowance = *remaining;
                    let mut total = initial.clone();
                    ctx.visit_collection(source, component, &mut |item| {
                        budget.charge(BudgetKind::Scans, 1)?;
                        budget.charge(BudgetKind::Nodes, 1)?;
                        let mut left = allowance;
                        let mut eval = |range| {
                            let value = Self::run(
                                plan,
                                ctx,
                                budget,
                                regs,
                                range,
                                Some(Candidate::Item(item)),
                                &mut left,
                            )?;
                            *remaining = (*remaining).min(left);
                            Ok::<_, KernelError>(value)
                        };
                        if !boolean(&eval(pc + 1..project)?)? {
                            return Ok(false);
                        }
                        match reducer {
                            Exists => {
                                total = Value::Bool(true);
                                return Ok(true);
                            }
                            Count => total = add(&total, &Value::Int(1))?,
                            All => {
                                if !boolean(&eval(project..resume)?)? {
                                    total = Value::Bool(false);
                                    return Ok(true);
                                }
                            }
                            Sum => total = add(&total, &eval(project..resume)?)?,
                            Min | Max => {
                                let value = eval(project..resume)?;
                                if !numeric::is_numeric(&value) {
                                    return Err(invalid("expected numeric collection item"));
                                }
                                if total == Value::Null
                                    || compare(&value, &total)?
                                        == (if reducer == Min {
                                            Ordering::Less
                                        } else {
                                            Ordering::Greater
                                        })
                                {
                                    total = value;
                                }
                            }
                            Any => return Err(invalid("unsupported collection reducer")),
                        }
                        Ok(false)
                    })?;
                    regs[output] = Some(Cow::Owned(total));
                    pc = resume;
                    continue;
                }
                HasComp(d, r, comp) => {
                    index(d)?;
                    let has = ctx.has_comp(entity(read(r)?)?, comp)?;
                    (d, Cow::Owned(Value::Bool(has)))
                }
                EnumLiteral(d, comp, i, ref member) => {
                    let field = plan
                        .fields
                        .get(usize::from(i))
                        .ok_or_else(|| invalid("unknown field index"))?;
                    (d, Cow::Owned(ctx.enum_literal(comp, field, member)?))
                }
                GetField(d, r, comp, i) | GetEnumField(d, r, comp, i) => {
                    index(d)?;
                    let field = plan
                        .fields
                        .get(usize::from(i))
                        .ok_or_else(|| invalid("unknown field index"))?;
                    (
                        d,
                        Cow::Owned(if matches!(op, GetEnumField(..)) {
                            ctx.get_enum_field(entity(read(r)?)?, comp, field)?
                        } else {
                            ctx.get_field(entity(read(r)?)?, comp, field)?
                        }),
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
                    if !numeric::is_numeric(left) && !matches!(left, Value::Str(_)) {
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
                    (d, Cow::Owned(builtin::call(f, &values, budget)?))
                }
            };
            numeric::validate(&value)?;
            regs[index(dst)?] = Some(value);
            pc += 1;
        }
        Err(invalid("expression ended without return"))
    }
}
