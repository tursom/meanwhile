use crate::{EntityId, EntityRef, Value};
use num_traits::Zero;

// Ratio's serde implementation preserves unreduced input. Reduce at both
// boundaries so a negative denominator or redundant factors cannot survive.
pub(super) mod rational {
    use num_rational::BigRational;
    use num_traits::Zero;
    use serde::{Deserialize, Serialize};

    pub fn serialize<S: serde::Serializer>(value: &BigRational, s: S) -> Result<S::Ok, S::Error> {
        if value.denom().is_zero() {
            return Err(serde::ser::Error::custom("zero denominator"));
        }
        value.reduced().serialize(s)
    }

    pub fn deserialize<'de, D: serde::Deserializer<'de>>(d: D) -> Result<BigRational, D::Error> {
        Ok(BigRational::deserialize(d)?.reduced())
    }
}

fn bytes(out: &mut Vec<u8>, data: &[u8]) {
    out.extend_from_slice(&(data.len() as u64).to_be_bytes());
    out.extend_from_slice(data);
}

impl Value {
    /// Deterministic hash input, independent of serializer features and host
    /// word size. One-byte tags, big-endian integers, u64 lengths and counts.
    /// Use `Ord` for comparisons, since these bytes are not order preserving.
    pub fn canonical_bytes(&self) -> Vec<u8> {
        let mut out = Vec::new();
        self.encode_into(&mut out);
        out
    }

    fn encode_into(&self, out: &mut Vec<u8>) {
        match self {
            Self::Null => out.push(0),
            Self::Bool(v) => out.extend_from_slice(&[1, u8::from(*v)]),
            Self::Int(v) => {
                out.push(2);
                out.extend_from_slice(&v.to_be_bytes());
            }
            Self::Decimal(v) => {
                out.push(3);
                // Public fields allow equivalent representations even outside
                // the constructor. Normalize without overflowing an i32 scale.
                let digits = v.coeff.to_str_radix(10);
                let (coeff, scale) = if v.coeff.is_zero() {
                    ("0", 0i64)
                } else {
                    let coeff = digits.trim_end_matches('0');
                    (
                        coeff,
                        i64::from(v.scale) + (digits.len() - coeff.len()) as i64,
                    )
                };
                bytes(out, coeff.as_bytes());
                out.extend_from_slice(&scale.to_be_bytes());
            }
            Self::Rational(v) => {
                out.push(4);
                // Invalid new_raw(_, 0) is rejected by serde. Avoid panicking
                // if an in-memory caller passes it to this infallible method.
                let reduced;
                let v = if v.denom().is_zero() {
                    v
                } else {
                    reduced = v.reduced();
                    &reduced
                };
                bytes(out, &v.numer().to_signed_bytes_be());
                bytes(out, &v.denom().to_signed_bytes_be());
            }
            Self::Str(v) => {
                out.push(5);
                bytes(out, v.as_bytes());
            }
            Self::Ref(v) => {
                out.push(6);
                let id = match v {
                    EntityRef::Persistent { scope, id } => {
                        out.push(0);
                        bytes(out, scope.0.as_bytes());
                        id
                    }
                    EntityRef::Ephemeral { overlay, id } => {
                        out.push(1);
                        out.extend_from_slice(&overlay.0.to_be_bytes());
                        id
                    }
                };
                match id {
                    EntityId::Node(n) => {
                        out.push(0);
                        bytes(out, n.0.as_bytes());
                    }
                    EntityId::Edge(e) => {
                        out.push(1);
                        bytes(out, e.0.as_bytes());
                    }
                }
            }
            Self::List(items) => {
                out.push(7);
                out.extend_from_slice(&(items.len() as u64).to_be_bytes());
                for item in items {
                    item.encode_into(out);
                }
            }
            Self::Map(items) => {
                out.push(8);
                out.extend_from_slice(&(items.len() as u64).to_be_bytes());
                for (key, item) in items {
                    bytes(out, key.as_bytes());
                    item.encode_into(out);
                }
            }
            Self::Float(v) => {
                out.push(9);
                out.extend_from_slice(&v.get().to_be_bytes());
            }
        }
    }
}
