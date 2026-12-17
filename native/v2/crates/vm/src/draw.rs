use crate::{compare, invalid, numeric};
use meanwhile_model::{ErrorCode, KernelError, Value};
use num_bigint::BigUint;
use num_traits::ToPrimitive;
use sha2::{Digest, Sha256};
use std::collections::BTreeSet;

/// Uniform, deterministic draw in the inclusive interval `[low, high]`.
/// Give each draw site its own canonical key, including a sequence number
/// when the site can occur more than once. No shared random state is used.
pub fn draw(seed: &[u8], key: &Value, low: i64, high: i64) -> Result<i64, KernelError> {
    if low > high {
        return Err(invalid("empty draw interval"));
    }
    let prefix = Sha256::new()
        .chain_update(b"meanwhile.draw/1")
        .chain_update((seed.len() as u64).to_be_bytes())
        .chain_update(seed)
        .chain_update(key.canonical_bytes());
    let width = BigUint::from((i128::from(high) - i128::from(low) + 1) as u128);
    let space = BigUint::from(1u8) << 256usize;
    let cutoff = &space - (&space % &width);
    // Reject the incomplete final bucket to avoid modulo bias.
    for retry in 0u32..64 {
        let hash = prefix.clone().chain_update(retry.to_be_bytes()).finalize();
        let sample = BigUint::from_bytes_be(&hash);
        if sample < cutoff {
            let offset = (sample % width)
                .to_u64()
                .ok_or_else(|| invalid("invalid draw offset"))?;
            return Ok((i128::from(low) + i128::from(offset)) as i64);
        }
    }
    Err(KernelError::new(
        ErrorCode::BudgetExceeded,
        "draw retry limit exceeded",
    ))
}

/// Pick the highest-priority candidate from `(identity, priority)` pairs.
/// Unique identities and canonical tie ordering make the result independent
/// of input order. Only tied leaders participate in the lottery.
pub fn compete(seed: &[u8], candidates: &[(Value, Value)]) -> Result<Value, KernelError> {
    let mut best = &candidates
        .first()
        .ok_or_else(|| invalid("empty competition"))?
        .1;
    let mut seen = BTreeSet::new();
    let mut leaders = Vec::new();
    for (id, priority) in candidates {
        numeric::validate(id)?;
        numeric::validate(priority)?;
        if !seen.insert(id) {
            return Err(invalid("duplicate competitor"));
        }
        match compare(priority, best)? {
            std::cmp::Ordering::Less => continue,
            std::cmp::Ordering::Greater => {
                best = priority;
                leaders.clear();
            }
            std::cmp::Ordering::Equal => {}
        }
        leaders.push(id);
    }
    if leaders.len() == 1 {
        return Ok(leaders[0].clone());
    }
    leaders.sort_unstable();
    let key = Value::List(leaders.iter().copied().cloned().collect());
    let winner = draw(seed, &key, 0, (leaders.len() - 1) as i64)?;
    Ok(leaders[winner as usize].clone())
}
