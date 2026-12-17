use crate::{decimal, invalid};
use meanwhile_model::{Decimal40, KernelError, Value};
use num_traits::{Signed, Zero};
use Value::{Decimal, Int, Rational};

fn integer(n: Option<i64>) -> Result<Value, KernelError> {
    n.map(Int).ok_or_else(|| invalid("i64 arithmetic overflow"))
}

fn mismatch() -> KernelError {
    invalid("expected operands from the same numeric domain")
}

// In-memory callers can bypass the model's deserializer with Ratio::new_raw.
pub(super) fn validate(value: &Value) -> Result<(), KernelError> {
    if matches!(value, Rational(r) if r.denom().is_zero()) {
        return Err(invalid("zero rational denominator"));
    }
    Ok(())
}

/// Checked, domain-preserving addition shared by the VM and graph reducers.
pub fn add(a: &Value, b: &Value) -> Result<Value, KernelError> {
    match (a, b) {
        (Int(x), Int(y)) => integer(x.checked_add(*y)),
        (Decimal(x), Decimal(y)) => decimal::add(x, y).map(Decimal),
        (Rational(x), Rational(y)) => {
            validate(a)?;
            validate(b)?;
            Ok(Rational(x + y))
        }
        _ => Err(mismatch()),
    }
}

pub(super) fn sub(a: &Value, b: &Value) -> Result<Value, KernelError> {
    match (a, b) {
        (Int(x), Int(y)) => integer(x.checked_sub(*y)),
        (Decimal(x), Decimal(y)) => decimal::add(
            x,
            &Decimal40 {
                coeff: -&y.coeff,
                scale: y.scale,
            },
        )
        .map(Decimal),
        (Rational(x), Rational(y)) => Ok(Rational(x - y)),
        _ => Err(mismatch()),
    }
}

pub(super) fn mul(a: &Value, b: &Value) -> Result<Value, KernelError> {
    match (a, b) {
        (Int(x), Int(y)) => integer(x.checked_mul(*y)),
        (Decimal(x), Decimal(y)) => decimal::mul(x, y).map(Decimal),
        (Rational(x), Rational(y)) => Ok(Rational(x * y)),
        _ => Err(mismatch()),
    }
}

pub(super) fn div(a: &Value, b: &Value) -> Result<Value, KernelError> {
    match (a, b) {
        (Int(_), Int(0)) => Err(invalid("division by zero")),
        (Int(x), Int(y)) => integer(x.checked_div(*y)),
        (Decimal(x), Decimal(y)) => decimal::div(x, y).map(Decimal),
        (Rational(_), Rational(y)) if y.is_zero() => Err(invalid("division by zero")),
        (Rational(x), Rational(y)) => Ok(Rational(x / y)),
        _ => Err(mismatch()),
    }
}

pub(super) fn rem(a: &Value, b: &Value) -> Result<Value, KernelError> {
    match (a, b) {
        (Int(_), Int(0)) => Err(invalid("remainder by zero")),
        (Int(x), Int(y)) => integer(x.checked_rem(*y)),
        (Decimal(x), Decimal(y)) => decimal::rem(x, y).map(Decimal),
        (Rational(_), Rational(y)) if y.is_zero() => Err(invalid("remainder by zero")),
        (Rational(x), Rational(y)) => Ok(Rational(x % y)),
        _ => Err(mismatch()),
    }
}

pub(super) fn neg(a: &Value) -> Result<Value, KernelError> {
    match a {
        Int(x) => integer(x.checked_neg()),
        Decimal(x) => Ok(Decimal(Decimal40 {
            coeff: -&x.coeff,
            scale: x.scale,
        })),
        Rational(x) => Ok(Rational(-x)),
        _ => Err(mismatch()),
    }
}

pub(super) fn abs(a: &Value) -> Result<Value, KernelError> {
    match a {
        Int(x) => integer(x.checked_abs()),
        Decimal(x) => Ok(Decimal(Decimal40 {
            coeff: x.coeff.abs(),
            scale: x.scale,
        })),
        Rational(x) => Ok(Rational(x.abs())),
        _ => Err(mismatch()),
    }
}
