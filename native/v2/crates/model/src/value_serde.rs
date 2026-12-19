use super::{canonical, BTreeMap, BigRational, Decimal40, EntityRef, FiniteF64};
use serde::de::value::{MapAccessDeserializer, SeqAccessDeserializer};
use serde::de::{Error, MapAccess, SeqAccess, Visitor};
use serde::{Deserialize, Deserializer, Serialize};

// Keep the public enum and Serde's tagged decoder on the same variant list.
macro_rules! value_type {
    ($($variants:tt)*) => {
        #[derive(Clone, Debug, Eq, PartialEq, Ord, PartialOrd, Serialize)]
        #[serde(tag = "t", content = "v", rename_all = "snake_case")]
        pub enum Value { $($variants)* }

        #[derive(Deserialize)]
        #[serde(remote = "Value", tag = "t", content = "v", rename_all = "snake_case")]
        enum Tagged { $($variants)* }
    };
}

value_type! {
    Null,
    Bool(bool),
    Int(i64),
    Decimal(Decimal40),
    Rational(#[serde(with = "canonical::rational")] BigRational),
    Str(String),
    Ref(EntityRef),
    List(Vec<Value>),
    Map(BTreeMap<String, Value>),
    Float(FiniteF64),
}

struct Compact;

impl<'de> Visitor<'de> for Compact {
    type Value = Value;

    fn expecting(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("a tagged value")
    }

    fn visit_map<A: MapAccess<'de>>(self, map: A) -> Result<Value, A::Error> {
        Tagged::deserialize(MapAccessDeserializer::new(map))
    }

    fn visit_seq<A: SeqAccess<'de>>(self, mut seq: A) -> Result<Value, A::Error> {
        // Compact MessagePack stores unit variants as ["null"]. Serde's
        // adjacent-tag visitor expects two elements even for a unit variant.
        if seq.size_hint() == Some(1) {
            if seq.next_element::<String>()?.as_deref() == Some("null") {
                return Ok(Value::Null);
            }
            return Err(Error::invalid_length(1, &self));
        }
        Tagged::deserialize(SeqAccessDeserializer::new(seq))
    }
}

impl<'de> Deserialize<'de> for Value {
    fn deserialize<D: Deserializer<'de>>(d: D) -> Result<Self, D::Error> {
        if d.is_human_readable() {
            Tagged::deserialize(d)
        } else {
            d.deserialize_struct("Value", &["t", "v"], Compact)
        }
    }
}
