use super::*;
use serde_json::json;

fn round_trip(value: &Value) -> Value {
    let blob = encode(255, value).unwrap();
    assert_eq!(encode(255, value).unwrap(), blob);
    let decoded = decode(255, &blob).unwrap();
    assert_eq!(&decoded, value);
    decoded
}

#[test]
fn v1_fixture() {
    // Calculated independently using Python struct, hashlib and zlib.crc32.
    let block = [
        77, 87, 66, 76, 1, 42, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 34, 0, 0, 0, 34, 0, 0, 0, 28, 93, 94,
        69, 217, 162, 178, 64, 212, 71, 86, 19, 241, 219, 117, 39, 79, 180, 57, 248, 40, 105, 97,
        71, 34, 53, 161, 169, 97, 228, 193, 74, 20, 128, 32, 255, 8, 1, 0, 0, 0, 1, 0, 0, 0, 107,
        7, 3, 0, 0, 0, 0, 4, 255, 255, 255, 255, 255, 255, 255, 255, 3, 255, 255, 255, 255, 255,
        255, 255, 255,
    ];
    let value = json!({"k": [null, -1, u64::MAX]});
    assert_eq!(decode(42, &block).unwrap(), value);
    assert_eq!(encode(42, &value).unwrap(), block);
}

#[test]
fn keeps_integer_range_and_distinguishes_finite_floats() {
    round_trip(&json!([
        i64::MIN,
        -1,
        0,
        i64::MAX,
        (i64::MAX as u64) + 1,
        u64::MAX
    ]));
    round_trip(&json!([1.0, 0.1, -1e10, f64::MAX, f64::from_bits(1)]));
    assert_ne!(encode(0, &json!(1)), encode(0, &json!(1.0)));
    assert_eq!(encode(0, &json!(-0.0)), encode(0, &json!(0.0)));
    assert_eq!(
        value::encode(&json!(1.25)).unwrap(),
        [9, 0, 0, 0, 0, 0, 0, 244, 63]
    );
    for v in [-0.0, f64::NAN, f64::INFINITY, f64::NEG_INFINITY] {
        let mut raw = vec![9];
        raw.extend_from_slice(&v.to_le_bytes());
        assert!(decode(1, &uncompressed(&raw)).is_err());
    }
    assert!(decode(1, &uncompressed(&[5, 0, 0, 0, 0, 0, 0, 0, 0])).is_err());
}

#[test]
fn content_address_binds_kind_and_requires_intact_block() {
    let value = json!([1, "data"]);
    let mut blob = encode(1, &value).unwrap();
    let expected = address(&blob).unwrap();
    assert_eq!(decode_at(&expected, &blob).unwrap(), (1, value.clone()));
    assert!(decode_at(&expected, &encode(2, &value).unwrap()).is_err());
    assert!(decode_at(&expected[..31], &blob).is_err());
    for len in 0..HEADER {
        assert!(address(&blob[..len]).is_err());
        assert!(decode_at(&expected, &blob[..len]).is_err());
    }
    blob[HEADER] ^= 1;
    fix_crc(&mut blob);
    assert!(decode_at(&expected, &blob).is_err());
}

#[test]
fn only_object_keys_are_sorted() {
    let value = json!({"雪\0": [true, false, "𐐀", "e\u{301}", "é"], "": [{}, [], null]});
    round_trip(&value);
    let reordered = json!({"": [{}, [], null], "雪\0": [true, false, "𐐀", "e\u{301}", "é"]});
    assert_eq!(encode(0, &value), encode(0, &reordered));
    assert_ne!(encode(0, &json!({})), encode(0, &json!({"a": null})));
    assert_ne!(encode(0, &json!([1, 2])), encode(0, &json!([2, 1])));
}

#[test]
fn rejects_wrong_kind_corruption_and_truncation() {
    for value in [Value::Null, Value::String("x".repeat(8192))] {
        let blob = encode(1, &value).unwrap();
        assert!(decode(0, &blob).is_err());
        for i in 0..blob.len() {
            assert!(decode(1, &blob[..i]).is_err());
            let mut damaged = blob.clone();
            damaged[i] ^= 1;
            assert!(decode(1, &damaged).is_err(), "offset {i}");
        }
        let mut extra = blob;
        extra.push(0);
        assert!(decode(1, &extra).is_err());
    }
}

fn fix_crc(blob: &mut [u8]) {
    let crc = checksum(blob, &blob[HEADER..]);
    blob[56..HEADER].copy_from_slice(&crc);
}

// Exercise the parser behind both integrity checks.
fn uncompressed(raw: &[u8]) -> Vec<u8> {
    let mut blob = encode(1, &Value::Null).unwrap();
    blob.truncate(HEADER);
    blob.extend_from_slice(raw);
    let len = (raw.len() as u32).to_le_bytes();
    blob[16..20].copy_from_slice(&len);
    blob[20..24].copy_from_slice(&len);
    let hash = digest(&blob, raw);
    blob[24..56].copy_from_slice(&hash);
    fix_crc(&mut blob);
    blob
}

#[test]
fn rejects_unsupported_headers_and_forged_crc() {
    for i in [0, 4, 6, 7, 8, 12, 24, HEADER] {
        let mut blob = encode(1, &Value::Null).unwrap();
        blob[i] ^= 1;
        fix_crc(&mut blob);
        assert!(decode(1, &blob).is_err(), "offset {i}");
    }
    let mut blob = encode(1, &Value::Null).unwrap();
    blob[5] = 2;
    fix_crc(&mut blob);
    assert!(decode(2, &blob).is_err());
}

#[test]
fn rejects_malformed_and_noncanonical_values() {
    let bad: &[&[u8]] = &[
        &[255],
        &[0, 0],
        &[3, 1],
        &[4, 0, 0, 0, 0, 0, 0, 0, 0],
        &[5, 0, 0, 0, 0, 0, 0, 240, 127],
        &[5, 0, 0, 0, 0, 0, 0, 248, 127],
        &[6, 1, 0, 0, 0, 255],
        &[6, 255, 255, 255, 255],
        &[7, 255, 255, 255, 255],
        &[7, 2, 0, 0, 0, 0],
        &[8, 1, 0, 0, 0, 0, 0, 0, 0],
        &[8, 2, 0, 0, 0, 1, 0, 0, 0, b'a', 0, 1, 0, 0, 0, b'a', 1],
        &[8, 2, 0, 0, 0, 1, 0, 0, 0, b'b', 0, 1, 0, 0, 0, b'a', 1],
    ];
    for raw in bad {
        assert!(decode(1, &uncompressed(raw)).is_err(), "{raw:?}");
    }
}

#[test]
fn compresses_large_values_without_changing_identity() {
    let small = Value::String("s".repeat(COMPRESS_AT - 6));
    assert_eq!(encode(1, &small).unwrap()[7], RAW);
    let large = Value::String("长段落\n".repeat(4096));
    round_trip(&large);
    let blob = encode(1, &large).unwrap();
    let plain = uncompressed(&value::encode(&large).unwrap());
    assert_eq!(blob[7], ZLIB);
    assert!(blob.len() < plain.len());
    assert_eq!(blob[24..56], plain[24..56]);
    assert_eq!(decode(1, &plain).unwrap(), large);
}

#[test]
fn bounds_inflation_and_rejects_unused_input() {
    let blob = encode(1, &Value::String("a".repeat(1 << 20))).unwrap();
    assert_eq!(blob[7], ZLIB);
    for len in [0, 4096, (1 << 20) + 6, MAX_BYTES as u32 + 1, u32::MAX] {
        let mut damaged = blob.clone();
        damaged[16..20].copy_from_slice(&len.to_le_bytes());
        fix_crc(&mut damaged);
        let expected = if len == 0 || len > MAX_BYTES as u32 {
            "invalid block lengths"
        } else {
            "invalid zlib stream or decompressed length"
        };
        assert_eq!(decode(1, &damaged).unwrap_err(), expected);
    }
    let mut tiny = blob[..HEADER + 2].to_vec();
    tiny[20..24].copy_from_slice(&2u32.to_le_bytes());
    fix_crc(&mut tiny);
    assert_eq!(decode(1, &tiny).unwrap_err(), "impossible zlib expansion");
    for suffix in [&[0][..], &blob[HEADER..]] {
        let mut damaged = blob.clone();
        damaged.extend_from_slice(suffix);
        let len = (damaged.len() - HEADER) as u32;
        damaged[20..24].copy_from_slice(&len.to_le_bytes());
        fix_crc(&mut damaged);
        assert!(decode(1, &damaged).is_err());
    }
}

#[test]
fn enforces_nesting_and_size_budgets() {
    let nested = (0..128).fold(Value::Null, |v, _| Value::Array(vec![v]));
    round_trip(&nested);
    assert!(encode(1, &Value::Array(vec![nested])).is_err());
    let mut raw = [7, 1, 0, 0, 0].repeat(129);
    raw.push(0);
    assert!(decode(1, &uncompressed(&raw)).is_err());
    assert!(encode(1, &Value::String("a".repeat(MAX_BYTES))).is_err());
    assert!(encode(1, &Value::Array(vec![Value::Null; 262_144])).is_err());
    let mut many = vec![7, 0, 0, 4, 0];
    many.resize(5 + 262_144, 0);
    assert!(decode(1, &uncompressed(&many)).is_err());
}
