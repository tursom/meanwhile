use crate::{Decimal40, ErrorCode, KernelError};
use num_bigint::{BigInt, Sign};
use num_traits::Zero;
use serde::{Deserialize, Serialize};
use std::{cmp::Ordering, str::FromStr};

const PRECISION: usize = 40;

#[derive(Serialize, Deserialize)]
#[serde(rename = "Decimal40")]
pub(super) struct Repr {
    coeff: BigInt,
    scale: i32,
}

impl Serialize for Decimal40 {
    fn serialize<S: serde::Serializer>(&self, s: S) -> Result<S::Ok, S::Error> {
        let Self { coeff, scale } =
            Self::new(self.coeff.clone(), self.scale).map_err(serde::ser::Error::custom)?;
        Repr { coeff, scale }.serialize(s)
    }
}

impl TryFrom<Repr> for Decimal40 {
    type Error = KernelError;

    fn try_from(raw: Repr) -> Result<Self, Self::Error> {
        Self::new(raw.coeff, raw.scale)
    }
}

fn invalid() -> KernelError {
    KernelError::new(ErrorCode::SchemaInvalid, "invalid or out-of-range decimal")
}

impl Decimal40 {
    pub fn new(coeff: BigInt, scale: i32) -> Result<Self, KernelError> {
        Self::from_digits(
            coeff.sign() == Sign::Minus,
            &coeff.magnitude().to_str_radix(10),
            scale.into(),
        )
    }

    fn from_digits(negative: bool, digits: &str, scale: i64) -> Result<Self, KernelError> {
        let digits = digits.trim_start_matches('0');
        if digits.is_empty() {
            return Ok(Self {
                coeff: BigInt::zero(),
                scale: 0,
            });
        }
        let (head, tail) = digits.split_at(digits.len().min(PRECISION));
        let mut coeff = BigInt::parse_bytes(head.as_bytes(), 10).ok_or_else(invalid)?;
        let mut scale = scale.checked_add(tail.len() as i64).ok_or_else(invalid)?;
        // Inspect the entire discarded part once to avoid double rounding.
        if let Some((&first, rest)) = tail.as_bytes().split_first() {
            let odd = coeff.bit(0);
            if first > b'5' || (first == b'5' && (odd || rest.iter().any(|&d| d != b'0'))) {
                coeff += 1;
            }
        }
        while (&coeff % 10u8).is_zero() {
            coeff /= 10;
            scale = scale.checked_add(1).ok_or_else(invalid)?;
        }
        Ok(Self {
            coeff: if negative { -coeff } else { coeff },
            scale: scale.try_into().map_err(|_| invalid())?,
        })
    }
}

impl FromStr for Decimal40 {
    type Err = KernelError;

    fn from_str(input: &str) -> Result<Self, Self::Err> {
        let (mantissa, exponent) = match input.split_once(['e', 'E']) {
            Some((m, e)) => (m, e.parse::<i64>().map_err(|_| invalid())?),
            None => (input, 0),
        };
        let unsigned = mantissa.strip_prefix(['-', '+']).unwrap_or(mantissa);
        let (whole, fraction) = unsigned.split_once('.').unwrap_or((unsigned, ""));
        if (whole.is_empty() && fraction.is_empty())
            || !whole
                .bytes()
                .chain(fraction.bytes())
                .all(|b| b.is_ascii_digit())
        {
            return Err(invalid());
        }
        let scale = exponent
            .checked_sub(fraction.len() as i64)
            .ok_or_else(invalid)?;
        Self::from_digits(
            mantissa.starts_with('-'),
            &[whole, fraction].concat(),
            scale,
        )
    }
}

impl Ord for Decimal40 {
    fn cmp(&self, other: &Self) -> Ordering {
        if self.scale == other.scale {
            return self.coeff.cmp(&other.coeff);
        }
        let sign = self.coeff.sign();
        if sign != other.coeff.sign() || sign == Sign::NoSign {
            return sign.cmp(&other.coeff.sign());
        }
        // Compare decimal positions first, then aligned digits. Never allocate
        // a power of ten proportional to the difference between i32 scales.
        let a = self.coeff.magnitude().to_str_radix(10);
        let b = other.coeff.magnitude().to_str_radix(10);
        let order = (i64::from(self.scale) + a.len() as i64)
            .cmp(&(i64::from(other.scale) + b.len() as i64))
            .then_with(|| a.trim_end_matches('0').cmp(b.trim_end_matches('0')));
        if sign == Sign::Minus {
            order.reverse()
        } else {
            order
        }
    }
}

impl PartialOrd for Decimal40 {
    fn partial_cmp(&self, other: &Self) -> Option<Ordering> {
        Some(self.cmp(other))
    }
}

impl PartialEq for Decimal40 {
    fn eq(&self, other: &Self) -> bool {
        self.cmp(other).is_eq()
    }
}

impl Eq for Decimal40 {}
