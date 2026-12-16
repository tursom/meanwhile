//! Fixed-point enclosures. Round only when both endpoints give the same Decimal.
use super::decimal::{ten, Dec};
use super::{Result, INVALID, NONFINITE};
use num_bigint::BigInt;
use num_traits::{Signed, Zero};

struct Bounds(BigInt, BigInt);

impl Bounds {
    fn add_scaled(&mut self, other: Self, k: i64) {
        let Self(lo, hi) = if k < 0 { Self(other.1, other.0) } else { other };
        self.0 += lo * k;
        self.1 += hi * k;
    }
}

fn refine(mut bounds: impl FnMut(&BigInt) -> Bounds) -> Result<Dec> {
    for digits in [64, 128, 256, 512, 1024] {
        let Bounds(lo, hi) = bounds(&ten(digits));
        let round = |coef| Dec { coef, exp: -digits }.context();
        match (round(lo), round(hi)) {
            (Ok(a), Ok(b)) if a.cmp(&b).is_eq() => return Ok(a),
            (Err(_), Err(_)) => return Err(INVALID),
            _ => (),
        }
    }
    Err(INVALID)
}

// ln(a/b) = 2 atanh((a-b)/(a+b)), 1 <= a/b <= 2. Powers contract by
// at least 9x: each loses < 2 scale units, each division < 1, tail < 3.
fn log_ratio(a: &BigInt, b: &BigInt, scale: &BigInt) -> Bounds {
    let n = a - b;
    let d = a + b;
    let mut power = scale * &n / &d;
    let (n2, d2) = (&n * &n, &d * &d);
    let mut sum = BigInt::zero();
    let mut i = 1;
    while !power.is_zero() {
        sum += &power / i;
        power = power * &n2 / &d2;
        i += 2;
    }
    sum *= 2;
    let high = &sum + 3 * (i + 1);
    Bounds(sum, high)
}

impl Dec {
    pub fn ln(&self) -> Result<Self> {
        if self.coef.is_negative() {
            return Err(INVALID);
        }
        if self.coef.is_zero() {
            return Err(NONFINITE);
        }
        if self.cmp(&Self::int(1)).is_eq() {
            return Ok(Self::int(0));
        }
        // x = (a/b) * 2^s * 10^k and 10 = 2^3 * (5/4).
        let k = self.adjusted();
        let mut b = ten(k - self.exp);
        let mut s = 0;
        while self.coef >= &b * 2 {
            b *= 2;
            s += 1;
        }
        refine(|scale| {
            let mut v = log_ratio(&self.coef, &b, scale);
            v.add_scaled(log_ratio(&2.into(), &1.into(), scale), 3 * k + s);
            v.add_scaled(log_ratio(&5.into(), &4.into(), scale), k);
            v
        })
    }

    pub fn exp(&self) -> Result<Self> {
        // Immediately below 1 the last place is 1e-40; above 1 it is 1e-39.
        if self.coef.is_zero() || self.adjusted() < -41 {
            return Ok(Self::int(1));
        }
        if self.adjusted() > 2
            || self.coef.abs() * ten(self.exp.max(0)) > ten((-self.exp).max(0)) * 256
        {
            return Err(INVALID);
        }
        // Sum exp(|x|/1024) on [0, 1/4]. Each floored term loses < 2
        // units including propagated error. Square and invert outward.
        let n = self.coef.abs() * ten(self.exp.max(0));
        let d = ten((-self.exp).max(0)) * 1024u32;
        refine(|scale| {
            let mut lo = scale.clone();
            let mut term = scale.clone();
            let mut i = 0;
            while !term.is_zero() {
                i += 1;
                term = term * &n / (&d * i);
                lo += &term;
            }
            let mut hi: BigInt = &lo + 2 * i + 2;
            for _ in 0..10 {
                lo = &lo * &lo / scale;
                hi = &hi * &hi / scale + 1;
            }
            if self.coef.is_negative() {
                Bounds(scale * scale / hi, scale * scale / lo + 1)
            } else {
                Bounds(lo, hi)
            }
        })
    }
}
