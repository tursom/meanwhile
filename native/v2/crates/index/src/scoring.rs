//! Pure paged batch operations. A supplied active set selects pages by key
//! before traversing their rows. Output page keys and row offsets are stable.

use meanwhile_model::{ErrorCode, KernelError};
use std::collections::{BTreeMap, BTreeSet};
use std::num::NonZeroU64;

pub type Pages<T> = BTreeMap<u64, Vec<T>>;

fn evaluate<T, U>(
    pages: &Pages<T>,
    active: Option<&BTreeSet<u64>>,
    score: impl Fn(&T) -> U,
) -> Pages<U> {
    let page = |(&key, rows): (&u64, &Vec<T>)| (key, rows.iter().map(&score).collect());
    match active {
        Some(ids) => ids
            .iter()
            .filter_map(|id| pages.get_key_value(id))
            .map(page)
            .collect(),
        None => pages.iter().map(page).collect(),
    }
}

/// Clamped piecewise-linear interpolation. Between adjacent knots, round
/// toward the left ordinate. Differences may span the entire i64 range.
pub fn curve_batch(
    points: &[(i64, i64)],
    pages: &Pages<i64>,
    active: Option<&BTreeSet<u64>>,
) -> Result<Pages<i64>, KernelError> {
    if points.is_empty() || !points.windows(2).all(|pair| pair[0].0 < pair[1].0) {
        return Err(KernelError::new(
            ErrorCode::SchemaInvalid,
            "expected strictly increasing curve knots",
        ));
    }
    Ok(evaluate(pages, active, |&x| {
        let right = points.partition_point(|p| p.0 <= x);
        if right == 0 {
            return points[0].1;
        }
        let (x0, y0) = points[right - 1];
        let Some(&(x1, y1)) = points.get(right) else {
            return y0;
        };
        let delta =
            u128::from(y1.abs_diff(y0)) * u128::from(x.abs_diff(x0)) / u128::from(x1.abs_diff(x0));
        // The interpolated value lies between the two i64 ordinates, even
        // when the unsigned distance between them is larger than i64::MAX.
        let delta = delta as i128;
        (i128::from(y0) + if y1 >= y0 { delta } else { -delta }) as i64
    }))
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct Retention {
    pub base: u64,
    pub anchor: u64,
    pub stability: NonZeroU64,
}

/// Lose one unit per full stability interval since the anchor. Future rows
/// and rows that have exhausted their base score both contribute zero.
pub fn retention_batch(
    now: u64,
    pages: &Pages<Retention>,
    active: Option<&BTreeSet<u64>>,
) -> Pages<u64> {
    evaluate(pages, active, |row| {
        let Some(age) = now.checked_sub(row.anchor) else {
            return 0;
        };
        row.base.saturating_sub(age / row.stability)
    })
}
