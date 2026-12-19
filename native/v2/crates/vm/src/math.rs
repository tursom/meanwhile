use crate::numeric::{float, integer, is_numeric};
use crate::{compare, invalid};
use meanwhile_blueprint::MathFn;
use meanwhile_model::{KernelError, Value};
use num_traits::{Signed, ToPrimitive};
use std::{cmp::Ordering, f64::consts};

pub(super) fn call(f: MathFn, args: &[&Value]) -> Result<Value, KernelError> {
    use MathFn::*;
    use Value::{Decimal, Float as F, Int, Rational};

    match (f, args) {
        (Float, [Int(x)]) => float(*x as f64),
        // A saturating `as i64` would silently accept 2^63 (i64::MAX as f64).
        (FloorInt, [F(x)]) => integer(libm::floor(x.get()).to_i64()),
        (CeilInt, [F(x)]) => integer(libm::ceil(x.get()).to_i64()),
        (RoundInt, [F(x)]) => integer(libm::round(x.get()).to_i64()),
        (TruncInt, [F(x)]) => integer(libm::trunc(x.get()).to_i64()),
        (Isqrt, [Int(x)]) => x
            .checked_isqrt()
            .map(Int)
            .ok_or_else(|| invalid("negative integer square root")),
        (Gcd, [Int(x), Int(y)]) => integer(gcd(*x, *y).to_i64()),
        (Lcm, [Int(0), Int(_)] | [Int(_), Int(0)]) => Ok(Int(0)),
        (Lcm, [Int(x), Int(y)]) => {
            let product = i128::from(*x) * i128::from(*y);
            integer((product.abs() / gcd(*x, *y)).to_i64())
        }
        (FloorDiv | CeilDiv | RoundDiv, [Int(x), Int(y)]) => divide(f, i128::from(*x), *y),
        (MulDiv, [Int(x), Int(y), Int(z)]) => divide(f, i128::from(*x) * i128::from(*y), *z),
        (Min | Max, [x, y]) if is_numeric(x) => {
            let best = match (f, compare(x, y)?) {
                (Min, Ordering::Greater) | (Max, Ordering::Less) => *y,
                _ => *x,
            };
            Ok(best.clone())
        }
        (Sign, [Int(x)]) => Ok(sign(x)),
        (Sign, [F(x)]) => Ok(sign(&x.get())),
        (Sign, [Decimal(x)]) => Ok(sign(&x.coeff)),
        (Sign, [Rational(x)]) => Ok(sign(x)),
        (Sqrt, [F(x)]) => float(libm::sqrt(x.get())),
        (Cbrt, [F(x)]) => float(libm::cbrt(x.get())),
        (Exp, [F(x)]) => float(libm::exp(x.get())),
        (Exp2, [F(x)]) => float(libm::exp2(x.get())),
        (Expm1, [F(x)]) => float(libm::expm1(x.get())),
        (Log, [F(x)]) => float(libm::log(x.get())),
        (Log2, [F(x)]) => float(libm::log2(x.get())),
        (Log10, [F(x)]) => float(libm::log10(x.get())),
        (Log1p, [F(x)]) => float(libm::log1p(x.get())),
        (Sin, [F(x)]) => float(libm::sin(x.get())),
        (Cos, [F(x)]) => float(libm::cos(x.get())),
        (Tan, [F(x)]) => float(libm::tan(x.get())),
        (Asin, [F(x)]) => float(libm::asin(x.get())),
        (Acos, [F(x)]) => float(libm::acos(x.get())),
        (Atan, [F(x)]) => float(libm::atan(x.get())),
        (Sinh, [F(x)]) => float(libm::sinh(x.get())),
        (Cosh, [F(x)]) => float(libm::cosh(x.get())),
        (Tanh, [F(x)]) => float(libm::tanh(x.get())),
        (Floor, [F(x)]) => float(libm::floor(x.get())),
        (Ceil, [F(x)]) => float(libm::ceil(x.get())),
        (Round, [F(x)]) => float(libm::round(x.get())),
        (Trunc, [F(x)]) => float(libm::trunc(x.get())),
        (Pow, [F(x), F(y)]) => float(libm::pow(x.get(), y.get())),
        (Atan2, [F(y), F(x)]) => float(libm::atan2(y.get(), x.get())),
        (Hypot, [F(x), F(y)]) => float(libm::hypot(x.get(), y.get())),
        (IsClose, [F(x), F(y), F(rel), F(abs)]) => is_close(x.get(), y.get(), rel.get(), abs.get()),
        (Pi, []) => float(consts::PI),
        (E, []) => float(consts::E),
        (Tau, []) => float(consts::TAU),
        (Sqrt2, []) => float(consts::SQRT_2),
        (Ln2, []) => float(consts::LN_2),
        (Ln10, []) => float(consts::LN_10),
        _ => Err(invalid("invalid math arguments")),
    }
}

fn sign(x: &impl Signed) -> Value {
    Value::Int(if x.is_zero() {
        0
    } else if x.is_negative() {
        -1
    } else {
        1
    })
}

fn gcd(x: i64, y: i64) -> i128 {
    let (mut a, mut b) = (i128::from(x).abs(), i128::from(y).abs());
    while b != 0 {
        (a, b) = (b, a % b);
    }
    a
}

// Even the product of two i64s fits in i128 with room to negate and round.
fn divide(f: MathFn, n: i128, divisor: i64) -> Result<Value, KernelError> {
    if divisor == 0 {
        return Err(invalid("division by zero"));
    }
    let d = i128::from(divisor);
    let (q, r) = (n / d, n % d);
    let direction = r.signum() * d.signum();
    let rounded = match f {
        MathFn::FloorDiv if direction < 0 => q - 1,
        MathFn::CeilDiv if direction > 0 => q + 1,
        MathFn::RoundDiv if 2 * r.abs() >= d.abs() => q + direction,
        _ => q, // MulDiv truncates toward zero.
    };
    integer(rounded.to_i64())
}

fn is_close(x: f64, y: f64, rel: f64, abs: f64) -> Result<Value, KernelError> {
    if rel < 0.0 || abs < 0.0 {
        return Err(invalid("negative tolerance"));
    }
    let magnitude = x.abs().max(y.abs());
    // |x-y| <= 2 * magnitude. Scale both sides together near f64::MAX
    // so two overflowing intermediates cannot compare equal as infinities.
    let close = if rel >= 2.0 {
        true
    } else if magnitude > f64::MAX / 2.0 {
        (x / 2.0 - y / 2.0).abs() <= (abs / 2.0).max(rel * (magnitude / 2.0))
    } else {
        (x - y).abs() <= abs.max(rel * magnitude)
    };
    Ok(Value::Bool(close))
}
