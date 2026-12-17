#![forbid(unsafe_code)]

use meanwhile_index::scoring::{curve_batch, retention_batch, Pages, Retention};
use meanwhile_model::ErrorCode;
use std::collections::BTreeSet;
use std::num::NonZeroU64;

#[test]
fn curves_clamp_interpolate_and_select_only_active_pages() {
    let input = Pages::from([
        (1, vec![-4, 0, 1, 3, 4, 6, 8]),
        (3, vec![2, 5]),
        (4, vec![]),
    ]);
    let knots = [(0, 0), (3, 10), (6, -1)];
    let all = curve_batch(&knots, &input, None).unwrap();
    assert_eq!(all[&1], [0, 0, 3, 10, 7, -1, -1]);
    let active = BTreeSet::from([2, 3, 4]);
    let subset = curve_batch(&knots, &input, Some(&active)).unwrap();
    assert_eq!(subset, Pages::from([(3, vec![6, 3]), (4, vec![])]));
    assert!(curve_batch(&knots, &input, Some(&BTreeSet::new()))
        .unwrap()
        .is_empty());
    assert_eq!(curve_batch(&[(1, 9)], &input, None).unwrap()[&3], [9, 9]);
}

#[test]
fn extreme_interpolation_and_invalid_curves() {
    let (l, h) = (i64::MIN, i64::MAX);
    let input = Pages::from([(0, vec![l, 0, h - 1, h])]);
    assert_eq!(curve_batch(&[(l, l), (h, h)], &input, None).unwrap(), input);
    assert_eq!(
        curve_batch(&[(l, h), (h, l)], &input, None).unwrap()[&0],
        [h, -1, l + 1, l]
    );
    for points in [vec![], vec![(1, 3), (1, 5)], vec![(9, 1), (0, 2)]] {
        assert_eq!(
            curve_batch(&points, &input, None).unwrap_err().code,
            ErrorCode::SchemaInvalid
        );
    }
}

#[test]
fn retention_floor_future_anchor_expiry_and_active_page_selection() {
    let row = |anchor| Retention {
        base: 2,
        anchor,
        stability: NonZeroU64::new(5).unwrap(),
    };
    let input = Pages::from([
        (0, vec![row(1)]),
        (
            9,
            vec![row(21), row(20), row(16), row(15), row(11), row(10)],
        ),
    ]);
    let active = BTreeSet::from([6, 9]);
    assert_eq!(
        retention_batch(20, &input, Some(&active)),
        Pages::from([(9, vec![0, 2, 2, 1, 1, 0])])
    );
    assert_eq!(retention_batch(u64::MAX, &input, None)[&0], [0]);
}
