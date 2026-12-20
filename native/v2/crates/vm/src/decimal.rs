//! Arithmetic on normalized coefficients. No allocation scales with the
//! distance between two arbitrary i32 exponents.

use crate::invalid;
use meanwhile_model::{Decimal40, KernelError};
use num_bigint::BigInt;
use num_traits::{Signed, Zero};

const PRECISION: u32 = 40;

pub(super) fn text(value: &Decimal40) -> String {
    // Bound zero padding even for an exponent at either i32 limit.
    if value.scale.unsigned_abs() > PRECISION {
        return format!("{}e{}", value.coeff, value.scale);
    }
    let mut digits = value.coeff.magnitude().to_string();
    let places = value.scale.unsigned_abs() as usize;
    if value.scale >= 0 {
        digits.extend(std::iter::repeat_n('0', places));
    } else if places < digits.len() {
        digits.insert(digits.len() - places, '.');
    } else {
        digits = format!("0.{}{}", "0".repeat(places - digits.len()), digits);
    }
    if value.coeff.is_negative() {
        digits.insert(0, '-');
    }
    digits
}

fn ten(n: u32) -> BigInt {
    BigInt::from(10).pow(n)
}

// Round once before checking the final scale. Removing trailing zeros can
// bring an intermediate exponent below i32::MIN back into range.
fn finish(coeff: BigInt, scale: i64) -> Result<Decimal40, KernelError> {
    let mut result = Decimal40::new(coeff, 0)?;
    if !result.coeff.is_zero() {
        result.scale = (scale + i64::from(result.scale))
            .try_into()
            .map_err(|_| invalid("decimal scale overflow"))?;
    }
    Ok(result)
}

pub(super) fn add(a: &Decimal40, b: &Decimal40) -> Result<Decimal40, KernelError> {
    let (hi, lo) = if a.scale >= b.scale { (a, b) } else { (b, a) };
    if hi.coeff.is_zero() {
        return Ok(lo.clone());
    }
    let gap = hi.scale.abs_diff(lo.scale);
    // Even a 40-digit low coefficient is then below half a unit in the
    // last place of a one-digit high coefficient, in either direction.
    if gap > 2 * PRECISION || lo.coeff.is_zero() {
        return Ok(hi.clone());
    }
    Decimal40::new(&hi.coeff * ten(gap) + &lo.coeff, lo.scale)
}

pub(super) fn mul(a: &Decimal40, b: &Decimal40) -> Result<Decimal40, KernelError> {
    finish(&a.coeff * &b.coeff, i64::from(a.scale) + i64::from(b.scale))
}

pub(super) fn div(a: &Decimal40, b: &Decimal40) -> Result<Decimal40, KernelError> {
    if b.coeff.is_zero() {
        return Err(invalid("division by zero"));
    }
    // The ratio of two nonzero 40-digit coefficients exceeds 10^-40.
    // Keep at least one guard digit, then encode any nonzero residual as
    // a sticky digit so a near tie can never round as an exact tie.
    let shift = 2 * PRECISION + 1;
    let n = &a.coeff * ten(shift);
    let mut q = &n / &b.coeff;
    let mut scale = i64::from(a.scale) - i64::from(b.scale) - i64::from(shift);
    if !(n % &b.coeff).is_zero() {
        q = &q * 10 + q.signum();
        scale -= 1;
    }
    finish(q, scale)
}

pub(super) fn rem(a: &Decimal40, b: &Decimal40) -> Result<Decimal40, KernelError> {
    if b.coeff.is_zero() {
        return Err(invalid("remainder by zero"));
    }
    let gap = a.scale.abs_diff(b.scale);
    if a.scale >= b.scale {
        // Reduce the alignment factor modulo the divisor before multiplying.
        let modulus = b.coeff.abs();
        let factor = BigInt::from(10).modpow(&gap.into(), &modulus);
        Decimal40::new((&a.coeff * factor) % modulus, b.scale)
    } else if gap >= PRECISION {
        Ok(a.clone())
    } else {
        Decimal40::new(&a.coeff % (&b.coeff * ten(gap)), a.scale)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn quotients_are_nearest_even_by_exact_integer_residual() {
        // Each absolute quotient is in [0.1, 10). Measure error in units
        // of its last significant digit, without using decimal division.
        for n in 10i32..=99 {
            for d in 10i32..=99 {
                let a = Decimal40::new(n.into(), 0).unwrap();
                let b = Decimal40::new(d.into(), 0).unwrap();
                let q = div(&a, &b).unwrap();
                let places = if n < d { 40 } else { 39 };
                let units = q.coeff * ten((q.scale + places).try_into().unwrap());
                let twice_error = (ten(places as u32) * n - &units * d).abs() * 2u8;
                let denominator = BigInt::from(d);
                assert!(
                    twice_error < denominator || (twice_error == denominator && !units.bit(0)),
                    "{n}/{d}"
                );
            }
        }
    }
}
