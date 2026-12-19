#![forbid(unsafe_code)]

use meanwhile_model::*;
use num_bigint::BigInt;
use num_rational::BigRational;
use serde::{
    de::value::{Error, MapDeserializer},
    Deserialize,
};
use std::collections::{BTreeMap, BTreeSet};

fn refs() -> Vec<EntityRef> {
    let mut refs = Vec::new();
    for id in [
        EntityId::Node(NodeId("x".into())),
        EntityId::Edge(EdgeId("x".into())),
    ] {
        refs.push(EntityRef::Persistent {
            scope: ScopeId("s".into()),
            id: id.clone(),
        });
        refs.push(EntityRef::Ephemeral {
            overlay: OverlayId(42),
            id,
        });
    }
    refs
}

fn variants() -> Vec<Value> {
    let mut values = vec![
        Value::Null,
        Value::Bool(false),
        Value::Bool(true),
        Value::Int(i64::MIN),
        Value::Int(1),
        Value::Int(i64::MAX),
        Value::Decimal("-0.00125".parse().unwrap()),
        Value::Decimal("1".parse().unwrap()),
        Value::Rational(BigRational::new((-1).into(), 3.into())),
        Value::Rational(BigRational::from_integer(1.into())),
        Value::Str("1".into()),
        Value::Str("雪\0".into()),
    ];
    let mut entities = refs();
    entities.sort();
    values.extend(entities.into_iter().map(Value::Ref));
    values.extend([
        Value::List(vec![]),
        Value::List(vec![Value::Null]),
        Value::Map(BTreeMap::new()),
        Value::Map(BTreeMap::from([("k".into(), Value::Null)])),
        Value::Float(FiniteF64::new(-f64::MAX).unwrap()),
        Value::Float(FiniteF64::new(-0.0).unwrap()),
        Value::Float(FiniteF64::new(f64::from_bits(1)).unwrap()),
        Value::Float(FiniteF64::new(f64::MAX).unwrap()),
    ]);
    values
}

#[test]
fn finite_float_has_one_zero_and_stable_binary64_bytes() {
    use std::collections::HashSet;
    for bad in [f64::NAN, f64::INFINITY, f64::NEG_INFINITY] {
        assert_eq!(FiniteF64::new(bad), None);
    }
    let zero = FiniteF64::new(0.0).unwrap();
    let negative = FiniteF64::new(-0.0).unwrap();
    assert_eq!(negative.get().to_bits(), 0);
    assert_eq!(negative.cmp(&zero), std::cmp::Ordering::Equal);
    assert_eq!(HashSet::from([negative, zero]).len(), 1);
    assert_eq!(
        Value::Float(negative).canonical_bytes(),
        Value::Float(zero).canonical_bytes()
    );
    assert_eq!(
        Value::Float(FiniteF64::new(1.25).unwrap()).canonical_bytes(),
        [9, 63, 244, 0, 0, 0, 0, 0, 0]
    );
}

#[test]
fn total_order_and_encoding_distinguish_all_tags_and_id_kinds() {
    let expected = variants();
    let mut actual = expected.clone();
    actual.reverse();
    actual.sort();
    assert_eq!(actual, expected);
    assert!(expected.windows(2).all(|w| w[0] < w[1]));
    let bytes: BTreeSet<_> = expected.iter().map(Value::canonical_bytes).collect();
    assert_eq!(bytes.len(), expected.len());
    assert_eq!(
        Value::Int(-2).canonical_bytes(),
        [2, 255, 255, 255, 255, 255, 255, 255, 254]
    );
    assert_eq!(
        Value::Str("雪".into()).canonical_bytes(),
        [5, 0, 0, 0, 0, 0, 0, 0, 3, 233, 155, 170]
    );
}

#[test]
fn canonical_form_ignores_insertion_order_scale_padding_and_common_factors() {
    let a = Value::Map(BTreeMap::from([
        (
            "d".into(),
            Value::Decimal(Decimal40 {
                coeff: (-1200).into(),
                scale: -1,
            }),
        ),
        (
            "z".into(),
            Value::Decimal(Decimal40 {
                coeff: 0.into(),
                scale: 17,
            }),
        ),
        (
            "r".into(),
            Value::Rational(BigRational::new_raw(10.into(), (-30).into())),
        ),
    ]));
    let b = Value::Map(BTreeMap::from([
        (
            "r".into(),
            Value::Rational(BigRational::new((-1).into(), 3.into())),
        ),
        ("z".into(), Value::Decimal("0".parse().unwrap())),
        ("d".into(), Value::Decimal("-120".parse().unwrap())),
    ]));
    assert_eq!(a, b);
    assert_eq!(a.canonical_bytes(), b.canonical_bytes());
    let pair = |a: &str, b: &str| Value::List(vec![Value::Str(a.into()), Value::Str(b.into())]);
    assert_ne!(
        pair("ab", "c").canonical_bytes(),
        pair("a", "bc").canonical_bytes()
    );
}

#[test]
fn serde_preserves_the_contract_tags_and_rejects_unknown_kinds() {
    let parse = |kind| {
        EntityId::deserialize(MapDeserializer::<_, Error>::new(
            [("kind", kind), ("id", "x")].into_iter(),
        ))
    };
    assert_eq!(parse("node").unwrap(), EntityId::Node(NodeId("x".into())));
    assert_eq!(parse("edge").unwrap(), EntityId::Edge(EdgeId("x".into())));
    assert!(parse("other").is_err());
    let input = MapDeserializer::<_, Error>::new([("t", "str"), ("v", "text")].into_iter());
    assert_eq!(
        Value::deserialize(input).unwrap(),
        Value::Str("text".into())
    );
}

// Independent reference reader for trusted fixtures. Keep the hash encoding
// testable without adding a public decoder or a format dependency to model.
fn read<const N: usize>(data: &mut &[u8]) -> [u8; N] {
    let (head, tail) = data.split_first_chunk().unwrap();
    *data = tail;
    *head
}

fn len(data: &mut &[u8]) -> usize {
    u64::from_be_bytes(read(data)) as usize
}

fn payload<'a>(data: &mut &'a [u8]) -> &'a [u8] {
    let size = len(data);
    let (head, tail) = data.split_at(size);
    *data = tail;
    head
}

fn string(data: &mut &[u8]) -> String {
    String::from_utf8(payload(data).to_vec()).unwrap()
}

fn id(data: &mut &[u8]) -> EntityId {
    match read(data) {
        [0] => EntityId::Node(NodeId(string(data))),
        [1] => EntityId::Edge(EdgeId(string(data))),
        _ => panic!("invalid id"),
    }
}

fn decode(data: &mut &[u8]) -> Value {
    match read(data) {
        [0] => Value::Null,
        [1] => Value::Bool(read::<1>(data) == [1]),
        [2] => Value::Int(i64::from_be_bytes(read(data))),
        [3] => {
            let coeff = string(data).parse().unwrap();
            let scale = i64::from_be_bytes(read(data)).try_into().unwrap();
            Value::Decimal(Decimal40::new(coeff, scale).unwrap())
        }
        [4] => Value::Rational(BigRational::new(
            BigInt::from_signed_bytes_be(payload(data)),
            BigInt::from_signed_bytes_be(payload(data)),
        )),
        [5] => Value::Str(string(data)),
        [6] => Value::Ref(match read(data) {
            [0] => EntityRef::Persistent {
                scope: ScopeId(string(data)),
                id: id(data),
            },
            [1] => EntityRef::Ephemeral {
                overlay: OverlayId(u32::from_be_bytes(read(data))),
                id: id(data),
            },
            _ => panic!("invalid origin"),
        }),
        [7] => Value::List((0..len(data)).map(|_| decode(data)).collect()),
        [8] => Value::Map(
            (0..len(data))
                .map(|_| (string(data), decode(data)))
                .collect(),
        ),
        [9] => Value::Float(FiniteF64::new(f64::from_be_bytes(read(data))).unwrap()),
        _ => panic!("invalid tag"),
    }
}

#[test]
fn canonical_round_trip_covers_nested_values_and_both_reference_origins() {
    let value = Value::Map(BTreeMap::from([
        ("".into(), Value::List(variants())),
        (
            "\0".into(),
            Value::Rational(BigRational::new(BigInt::from(2).pow(200), 3.into())),
        ),
    ]));
    let encoded = value.canonical_bytes();
    let mut remaining = encoded.as_slice();
    let decoded = decode(&mut remaining);
    assert!(remaining.is_empty());
    assert_eq!(decoded, value);
    assert_eq!(decoded.canonical_bytes(), encoded);
}
