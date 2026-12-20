use crate::{compare, invalid, numeric};
use meanwhile_blueprint::PureBuiltin;
use meanwhile_model::{BudgetKind, BudgetMeter, KernelError, Value};
use num_rational::BigRational;
use std::collections::{BTreeMap, BTreeSet};

pub(super) fn call(
    f: PureBuiltin,
    args: &[&Value],
    budget: &mut BudgetMeter,
) -> Result<Value, KernelError> {
    use PureBuiltin::*;
    use Value::*;
    match (f, args) {
        (Math(func), args) => crate::math::call(func, args),
        (Concat, [Str(left), Str(right)]) => {
            let bytes = left.len() + right.len();
            budget.charge(BudgetKind::Bytes, bytes as u64)?;
            let mut text = String::with_capacity(bytes);
            text.push_str(left);
            text.push_str(right);
            Ok(Str(text))
        }
        (ToStr, [value]) => {
            let text = match value {
                Str(s) => {
                    budget.charge(BudgetKind::Bytes, s.len() as u64)?;
                    return Ok(Str(s.clone()));
                }
                Bool(b) => b.to_string(),
                Int(n) => n.to_string(),
                Float(n) => n.get().to_string(),
                Decimal(n) => crate::decimal::text(n),
                Rational(n) => n.reduced().to_string(),
                _ => return Err(invalid("expected a number, bool or string")),
            };
            budget.charge(BudgetKind::Bytes, text.len() as u64)?;
            Ok(Str(text))
        }
        (Clamp, [x, lo, hi]) if numeric::is_numeric(x) => {
            if compare(lo, hi)?.is_gt() {
                return Err(invalid("inverted clamp bounds"));
            }
            compare(x, lo)?;
            Ok((*x).clamp(*lo, *hi).clone())
        }
        (MinNonNull | MaxNonNull, [_, ..]) => {
            let mut best = &Null;
            let order = if matches!(f, MinNonNull) {
                std::cmp::Ordering::Less
            } else {
                std::cmp::Ordering::Greater
            };
            for v in args.iter().copied().filter(|v| !matches!(v, Null)) {
                if matches!(best, Null) || compare(v, best)? == order {
                    best = v;
                }
            }
            Ok(best.clone())
        }
        (Abs, [x]) => numeric::abs(x),
        (Coalesce, [_, ..]) => Ok(args
            .iter()
            .copied()
            .find(|v| !matches!(v, Null))
            .unwrap_or(&Null)
            .clone()),
        (Len, [Str(s)]) => length(s.chars().count()),
        (Len, [List(xs)]) => length(xs.len()),
        (Len, [Map(map)]) => length(map.len()),
        (Contains, [Str(s), Str(part)]) => Ok(Bool(s.contains(part))),
        (Contains, [List(xs), x]) => Ok(Bool(xs.contains(x))),
        (Contains, [Map(map), Str(key)]) => Ok(Bool(map.contains_key(key))),
        (StartsWith, [Str(s), Str(prefix)]) => Ok(Bool(s.starts_with(prefix))),
        (MergeRankRrf, [_, ..]) => merge_rank(args),
        _ => Err(invalid("invalid builtin arguments")),
    }
}

fn length(n: usize) -> Result<Value, KernelError> {
    i64::try_from(n)
        .map(Value::Int)
        .map_err(|_| invalid("length overflow"))
}

// One ranked list per argument. Only the first occurrence in each list
// contributes 1 / (60 + one-based rank). Break exact ties by Value order.
fn merge_rank(args: &[&Value]) -> Result<Value, KernelError> {
    let mut scores = BTreeMap::<&Value, BigRational>::new();
    for arg in args {
        let Value::List(items) = arg else {
            return Err(invalid("expected ranked lists"));
        };
        let mut seen = BTreeSet::new();
        for (index, item) in items.iter().enumerate() {
            if seen.insert(item) {
                *scores.entry(item).or_default() += BigRational::new(1.into(), (61 + index).into());
            }
        }
    }
    let mut ranked: Vec<_> = scores.into_iter().collect();
    ranked.sort_by(|(_, a), (_, b)| b.cmp(a));
    Ok(Value::List(
        ranked.into_iter().map(|(item, _)| item.clone()).collect(),
    ))
}
