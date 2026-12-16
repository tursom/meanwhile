use crate::{Op, LIMIT, TYPE};
use num_bigint::BigInt;
use num_rational::BigRational;
use num_traits::{Signed, ToPrimitive};
use serde_json::{json, Value};
use std::cmp::Ordering;

const MAX_BITS: u64 = 4096;
const MAX_DIGITS: usize = 1234; // ceil(4096 * log10(2))
const OVERFLOW: &str = "E_TYPE_MISMATCH: arithmetic overflow";
const MISMATCH: &str = "E_TYPE_MISMATCH: incompatible operands";
const EXACT: &str = "E_TYPE_MISMATCH: expected exact scalar";

#[derive(Clone)]
pub(super) enum Scalar {
    Bool(bool),
    Int(i64),
    Ratio(Box<BigRational>),
}

fn check_bits(n: &BigInt) -> Result<(), String> {
    if n.bits() > MAX_BITS {
        return Err(format!("{LIMIT}: rational component too large"));
    }
    Ok(())
}

fn component(value: &Value) -> Result<BigInt, String> {
    if let Some(n) = value.as_i64() {
        return Ok(n.into());
    }
    let text = value.as_str().ok_or(EXACT)?;
    let digits = text.strip_prefix('-').unwrap_or(text);
    if digits.len() > MAX_DIGITS {
        return Err(format!("{LIMIT}: rational component too long"));
    }
    if digits.is_empty()
        || !digits.bytes().all(|c| c.is_ascii_digit())
        || (digits.starts_with('0') && text != "0")
    {
        return Err(EXACT.into());
    }
    let n = text.parse().map_err(|_| EXACT)?;
    check_bits(&n)?;
    Ok(n)
}

fn encode(n: &BigInt) -> Value {
    n.to_i64()
        .map(Value::from)
        .unwrap_or_else(|| Value::String(n.to_string()))
}

impl Scalar {
    pub(super) fn read(value: &Value) -> Result<Self, String> {
        if let Some(n) = value.as_i64() {
            return Ok(Self::Int(n));
        }
        if let Some(b) = value.as_bool() {
            return Ok(Self::Bool(b));
        }
        if value.as_object().is_some_and(|o| o.len() == 2) {
            let n = component(&value["numerator"])?;
            let d = component(&value["denominator"])?;
            if d.is_positive() {
                return Self::ratio(BigRational::new(n, d), EXACT);
            }
        }
        Err(EXACT.into())
    }

    pub(super) fn into_json(self) -> Value {
        match self {
            Self::Bool(b) => b.into(),
            Self::Int(n) => n.into(),
            Self::Ratio(r) => {
                json!({"numerator": encode(r.numer()), "denominator": encode(r.denom())})
            }
        }
    }

    fn ratio(r: BigRational, error: &str) -> Result<Self, String> {
        check_bits(r.numer())?;
        check_bits(r.denom())?;
        if r.numer() < &(r.denom() * i64::MIN) || r.numer() > &(r.denom() * i64::MAX) {
            return Err(error.into());
        }
        Ok(Self::Ratio(Box::new(r)))
    }

    pub(super) fn boolean(&self) -> Result<bool, String> {
        match self {
            Self::Bool(b) => Ok(*b),
            _ => Err(MISMATCH.into()),
        }
    }

    fn number(&self) -> Result<BigRational, String> {
        match self {
            Self::Int(n) => Ok(BigRational::from_integer((*n).into())),
            Self::Ratio(r) => Ok((**r).clone()),
            Self::Bool(_) => Err(MISMATCH.into()),
        }
    }

    fn compare(&self, rhs: &Self) -> Result<Ordering, String> {
        // Positive denominators and bounded BigInts allow exact cross products
        // without the data-dependent recursion of Ratio::cmp.
        match (self, rhs) {
            (Self::Int(x), Self::Int(y)) => Ok(x.cmp(y)),
            (Self::Int(x), Self::Ratio(y)) => Ok((y.denom() * *x).cmp(y.numer())),
            (Self::Ratio(x), Self::Int(y)) => Ok(x.numer().cmp(&(x.denom() * *y))),
            (Self::Ratio(x), Self::Ratio(y)) => {
                Ok((x.numer() * y.denom()).cmp(&(y.numer() * x.denom())))
            }
            _ => Err(MISMATCH.into()),
        }
    }

    pub(super) fn apply(op: Op, a: &Self, b: &Self, c: &Self) -> Result<Self, String> {
        use Op::*;
        use Scalar::*;
        Ok(match op {
            Delta => match (a, b) {
                (Int(now), Int(anchor)) if 0 <= *anchor && anchor <= now => Int(now - anchor),
                _ => return Err(format!("{TYPE}: invalid elapsed axis or anchor")),
            },
            And => Bool(a.boolean()? & b.boolean()?),
            Or => Bool(a.boolean()? | b.boolean()?),
            Not => Bool(!a.boolean()?),
            Eq if matches!(a, Bool(_)) => Bool(a.boolean()? == b.boolean()?),
            Eq => Bool(a.compare(b)?.is_eq()),
            Lt => Bool(a.compare(b)?.is_lt()),
            Lte => Bool(a.compare(b)?.is_le()),
            Gt => Bool(a.compare(b)?.is_gt()),
            Gte => Bool(a.compare(b)?.is_ge()),
            // Keep the first operand's representation on ties, like min/max.
            Min => if a.compare(b)?.is_gt() { b } else { a }.clone(),
            Max => if a.compare(b)?.is_lt() { b } else { a }.clone(),
            Clamp => {
                let x = if a.compare(b)?.is_lt() { b } else { a };
                if x.compare(c)?.is_gt() { c } else { x }.clone()
            }
            Floor | Ceil => match a {
                Int(_) => a.clone(),
                Ratio(r) => {
                    let rounded = if op == Floor { r.floor() } else { r.ceil() };
                    Int(rounded.to_integer().to_i64().ok_or(OVERFLOW)?)
                }
                Bool(_) => return Err(MISMATCH.into()),
            },
            Add | Sub | Mul | Div => {
                if let (Int(x), Int(y)) = (a, b) {
                    let n = match op {
                        Add => x.checked_add(*y),
                        Sub => x.checked_sub(*y),
                        Mul => x.checked_mul(*y),
                        _ => return Self::divide(a.number()?, b.number()?),
                    };
                    return n.map(Int).ok_or_else(|| OVERFLOW.into());
                }
                let (x, y) = (a.number()?, b.number()?);
                let result = match op {
                    Add => x + y,
                    Sub => x - y,
                    Mul => x * y,
                    _ => return Self::divide(x, y),
                };
                Self::ratio(result, OVERFLOW)?
            }
        })
    }

    fn divide(x: BigRational, y: BigRational) -> Result<Self, String> {
        if !y.is_positive() {
            return Err(format!("{TYPE}: expected positive divisor"));
        }
        Self::ratio(x / y, OVERFLOW)
    }
}
