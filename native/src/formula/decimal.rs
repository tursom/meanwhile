//! Finite coefficient × 10^exponent. Never expand an input exponent to allocate a number.
use super::{Result, ANGLE, INVALID, WRITE};
use num_bigint::BigInt;
use num_traits::{Signed, ToPrimitive, Zero};
use std::cmp::Ordering;

const PREC: i64 = 40;
const EMIN: i64 = -96;
const EMAX: i64 = 96;
const PI: &str = "3.1415926535897932384626433832795028841971693993751";

#[derive(Clone, Debug)]
pub(super) struct Dec {
    pub coef: BigInt,
    pub exp: i64,
}

pub(super) fn ten(n: i64) -> BigInt {
    debug_assert!((0..=4096).contains(&n));
    BigInt::from(10u8).pow(n as u32)
}

fn even(n: &BigInt, d: &BigInt, sticky: bool) -> BigInt {
    let q = n / d;
    let twice = (n % d).abs() * 2u8;
    if twice > *d || (twice == *d && (sticky || q.bit(0))) {
        q + n.signum()
    } else {
        q
    }
}

impl Dec {
    pub fn int(n: i64) -> Self {
        Self {
            coef: n.into(),
            exp: 0,
        }
    }

    pub fn pi() -> Self {
        Self::parse(PI).expect("decimal pi")
    }

    pub fn parse(text: &str) -> Result<Self> {
        let (raw, exp) = match text.split_once(['e', 'E']) {
            None => (text, 0),
            Some((raw, power)) => {
                let digits = power.strip_prefix(['+', '-']).unwrap_or(power);
                if digits.is_empty() || !digits.bytes().all(|c| c.is_ascii_digit()) {
                    return Err("ConversionSyntax");
                }
                (raw, power.parse::<i64>().map_err(|_| "InvalidOperation")?)
            }
        };
        let (whole, frac) = raw.split_once('.').unwrap_or((raw, ""));
        if !frac.bytes().all(|d| d.is_ascii_digit()) {
            return Err("ConversionSyntax");
        }
        let coef = format!("{whole}{frac}")
            .parse::<BigInt>()
            .map_err(|_| "ConversionSyntax")?;
        let exp = exp
            .checked_sub(frac.len() as i64)
            .ok_or("InvalidOperation")?;
        let value = Self { coef, exp };
        if !(-1_999_999_999_999_999_997..=999_999_999_999_999_999).contains(&exp)
            || value.adjusted() > 999_999_999_999_999_999
        {
            return Err("InvalidOperation");
        }
        Ok(value)
    }

    pub fn wire(&self) -> String {
        format!("{}e{}", self.coef, self.exp)
    }

    pub fn adjusted(&self) -> i64 {
        self.exp + self.coef.magnitude().to_str_radix(10).len() as i64 - 1
    }

    pub fn cmp(&self, b: &Self) -> Ordering {
        if self.coef.is_zero() || b.coef.is_zero() || self.coef.sign() != b.coef.sign() {
            return self.coef.cmp(&b.coef);
        }
        let order = self.adjusted().cmp(&b.adjusted());
        if order.is_eq() {
            let e = self.exp.min(b.exp);
            (&self.coef * ten(self.exp - e)).cmp(&(&b.coef * ten(b.exp - e)))
        } else if self.coef.is_negative() {
            order.reverse()
        } else {
            order
        }
    }

    // The context traps inexact tiny results, not exact subnormals. Division and
    // square root leave an extra digit plus a sticky bit for a single rounding.
    fn round(mut self, prec: i64, sticky: bool) -> Result<Self> {
        if self.coef.is_zero() {
            return Ok(Self::int(0));
        }
        let adj = self.adjusted();
        let target = adj.max(EMIN) + 1 - prec;
        if adj < target {
            return Err("Underflow");
        }
        if self.exp < target {
            let d = ten(target - self.exp);
            if adj < EMIN && (sticky || !(&self.coef % &d).is_zero()) {
                return Err("Underflow");
            }
            self.coef = even(&self.coef, &d, sticky);
            self.exp = target;
        }
        if self.adjusted() > EMAX {
            return Err("Overflow");
        }
        Ok(self)
    }

    pub fn context(self) -> Result<Self> {
        self.round(PREC, false).map_err(|_| INVALID)
    }

    pub fn capture(&self) -> Result<String> {
        let v = self.clone().round(24, false)?;
        let mut s = v.coef.magnitude().to_str_radix(10);
        if v.exp >= 0 {
            s.push_str(&"0".repeat(v.exp as usize));
        } else {
            let point = s.len() as i64 + v.exp;
            if point <= 0 {
                s = format!("0.{}{s}", "0".repeat((-point) as usize));
            } else {
                s.insert(point as usize, '.');
            }
            s.truncate(s.trim_end_matches('0').trim_end_matches('.').len());
        }
        if v.coef.is_negative() {
            s.insert(0, '-');
        }
        Ok(s)
    }

    pub fn write(&self) -> Result<i64> {
        if self.coef.is_zero() {
            return Ok(0);
        }
        if !(0..=18).contains(&self.adjusted()) {
            return Err(WRITE);
        }
        let n = self.integral("round");
        if !self.cmp(&n).is_eq() {
            return Err(WRITE);
        }
        (n.coef * ten(n.exp)).to_i64().ok_or(WRITE)
    }

    pub fn integral(&self, mode: &str) -> Self {
        if self.exp >= 0 || self.coef.is_zero() {
            return self.clone();
        }
        // A very small operand needs only its sign for directed rounding.
        let d = ten((-self.exp).min(self.adjusted() - self.exp + 2));
        let n = &self.coef;
        let coef = match mode {
            "floor" if n.is_negative() => (n - &d + 1) / d,
            "ceil" if n.is_positive() => (n + &d - 1) / d,
            "round" => even(n, &d, false),
            _ => n / d,
        };
        Self { coef, exp: 0 }
    }

    pub fn neg(&self) -> Self {
        Self {
            coef: -&self.coef,
            exp: self.exp,
        }
    }

    pub fn abs(&self) -> Result<Self> {
        Self {
            coef: self.coef.abs(),
            exp: self.exp,
        }
        .context()
    }

    pub fn add(&self, b: &Self) -> Result<Self> {
        if self.coef.is_zero() {
            return b.clone().context();
        }
        if b.coef.is_zero() {
            return self.clone().context();
        }
        let (hi, lo) = if self.exp >= b.exp {
            (self, b)
        } else {
            (b, self)
        };
        // Far below the last significant place only the direction of a tie matters.
        let shift = (hi.exp - lo.exp).min(PREC + 2 + (lo.adjusted() - lo.exp));
        let coef = &hi.coef * ten(shift)
            + if hi.exp - lo.exp > shift {
                lo.coef.signum()
            } else {
                lo.coef.clone()
            };
        Self {
            coef,
            exp: hi.exp - shift,
        }
        .context()
    }

    pub fn mul(&self, b: &Self) -> Result<Self> {
        Self {
            coef: &self.coef * &b.coef,
            exp: self.exp + b.exp,
        }
        .context()
    }

    pub fn div(&self, b: &Self) -> Result<Self> {
        if b.coef.is_zero() {
            return Err(INVALID);
        }
        if self.coef.is_zero() {
            return Ok(Self::int(0));
        }
        let shift = PREC + 1 + (b.adjusted() - b.exp) - (self.adjusted() - self.exp);
        let n = &self.coef * ten(shift.max(0));
        let d = &b.coef * ten((-shift).max(0));
        let v = Self {
            coef: &n / &d,
            exp: self.exp - b.exp - shift,
        };
        v.round(PREC, !(n % d).is_zero()).map_err(|_| INVALID)
    }

    pub fn sqrt(&self) -> Result<Self> {
        if self.coef.is_negative() {
            return Err(INVALID);
        }
        if self.coef.is_zero() {
            return Ok(Self::int(0));
        }
        let exp = self.adjusted().div_euclid(2) - PREC;
        let square = &self.coef * ten(self.exp - 2 * exp);
        let coef = square.sqrt();
        let sticky = &coef * &coef != square;
        Self { coef, exp }.round(PREC, sticky).map_err(|_| INVALID)
    }

    pub fn trig(&self, cosine: bool) -> Result<Self> {
        if self.abs()?.cmp(&Self::int(1_000_000_000_000)).is_gt() {
            return Err(ANGLE);
        }
        // Decimal.remainder_near uses the exact nearest-even quotient of x
        // and the already rounded period. Do not round their product first.
        let period = Self::pi().mul(&Self::int(2))?;
        let x = if self.coef.is_zero() || self.adjusted() < 0 {
            self.clone().context()?
        } else {
            let exp = self.exp.min(period.exp);
            let n = &self.coef * ten(self.exp - exp);
            let d = period.coef * ten(period.exp - exp);
            let coef = &n - even(&n, &d, false) * d;
            Self { coef, exp }.context()?
        };
        let mut term = if cosine { Self::int(1) } else { x.clone() };
        let mut total = term.clone();
        for i in ((if cosine { 1 } else { 2 })..80).step_by(2) {
            term = term.neg().mul(&x)?.mul(&x)?.div(&Self::int(i * (i + 1)))?;
            total = total.add(&term)?;
            if term.coef.is_zero() || term.adjusted() < -44 {
                break;
            }
        }
        Ok(total)
    }
}
