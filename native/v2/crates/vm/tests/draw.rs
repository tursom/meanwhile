#![forbid(unsafe_code)]

use meanwhile_model::{ErrorCode, Value::*};
use meanwhile_vm::{compete, draw};

#[test]
fn sha256_replay_vectors_and_inclusive_bounds() {
    let key = Str("site".into());
    for _ in 0..4 {
        assert_eq!(draw(b"seed", &key, -100, 100), Ok(86));
        assert_eq!(draw(b"seed2", &key, -100, 100), Ok(62));
        assert_eq!(
            draw(b"seed", &key, i64::MIN, i64::MAX),
            Ok(7_898_262_211_087_184_976)
        );
    }
    for bound in [i64::MIN, 0, i64::MAX] {
        assert_eq!(draw(b"", &Null, bound, bound), Ok(bound));
    }
    assert_eq!(
        draw(b"seed", &key, 1, -1).unwrap_err().code,
        ErrorCode::SchemaInvalid
    );
}

#[test]
fn canonical_keys_are_independent_of_map_order_and_decimal_spelling() {
    let key = |s: &str, rev: bool| {
        let mut entries = [
            ("x".into(), Decimal(s.parse().unwrap())),
            ("y".into(), Int(7)),
        ];
        if rev {
            entries.reverse();
        }
        Map(entries.into())
    };
    let pick = |key| draw(b"\0\xff", &key, i64::MIN, i64::MAX).unwrap();
    assert_eq!(pick(key("10.00", false)), pick(key("1e1", true)));
    assert_ne!(pick(key("10", false)), pick(key("11", false)));
}

#[test]
fn competition_is_priority_first_and_invariant_under_permutation() {
    let a = (Int(1), Int(7));
    let b = (Int(2), Int(7));
    let low = (Int(0), Int(6));
    let mut entrants = vec![low.clone(), a.clone(), b.clone()];
    assert_eq!(compete(b"x", &entrants[..2]), Ok(Int(1)));
    let mut winners = std::collections::BTreeSet::new();
    for seed in 0..32 {
        let expected = compete(&[seed], &[a.clone(), b.clone()]).unwrap();
        winners.insert(expected.clone());
        for _ in 0..3 {
            entrants.rotate_left(1);
            assert_eq!(compete(&[seed], &entrants), Ok(expected.clone()));
            entrants.reverse();
            assert_eq!(compete(&[seed], &entrants), Ok(expected.clone()));
            entrants.reverse();
        }
    }
    assert_eq!(winners, [Int(1), Int(2)].into());
    assert!(compete(b"", &[]).is_err());
    assert!(compete(b"", &[a.clone(), a]).is_err());
    assert!(compete(b"", &[low, (Int(3), Bool(false))]).is_err());
}
