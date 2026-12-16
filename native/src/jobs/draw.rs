//! jobs.sha256/1. Seeds cross JSON as signed decimal text, never as a float.
use super::*;
use sha2::{Digest, Sha256};

const MAX_SEED: &str =
    "115792089237316195423570985008687907853269984665640564039457584007913129639935";

fn frame(buf: &mut Vec<u8>, tag: u8, bytes: &[u8]) {
    buf.push(tag);
    buf.extend((bytes.len() as u64).to_be_bytes());
    buf.extend(bytes);
}

fn encode(buf: &mut Vec<u8>, x: &Value) -> Result<()> {
    match x {
        Value::String(s) => frame(buf, b's', s.as_bytes()),
        Value::Number(n) if n.is_i64() => frame(buf, b'i', n.to_string().as_bytes()),
        Value::Null => frame(buf, b'n', &[]),
        Value::Array(items) => {
            let mut data = Vec::new();
            for item in items {
                encode(&mut data, item)?;
            }
            frame(buf, b'l', &data);
        }
        _ => return Err("expected an ordered draw key"),
    }
    Ok(())
}

pub(super) fn digest(x: &Value) -> Result<String> {
    let mut data = Vec::new();
    encode(&mut data, x)?;
    Ok(hex::encode(Sha256::digest(data)))
}

fn modulo(bytes: &[u8], width: u64) -> u64 {
    bytes
        .iter()
        .fold(0u128, |n, b| ((n << 8) + *b as u128) % width as u128) as u64
}

fn sample(key: &[u8], width: u64, mut hash: impl FnMut(&[u8]) -> [u8; 32]) -> Result<u64> {
    // The rejected suffix has fewer than 2^54 values. It only intersects
    // the last 64-bit limb when every more significant byte is 0xff.
    let tail = (modulo(&[255; 32], width) + 1) % width;
    let mut input = key.to_vec();
    for retry in 0..64 {
        input.truncate(key.len());
        frame(&mut input, b'i', retry.to_string().as_bytes());
        let bytes = hash(&input);
        let low = u64::from_be_bytes(bytes[24..].try_into().unwrap());
        if bytes[..24] != [255; 24] || u64::MAX - low >= tail {
            return Ok(modulo(&bytes, width));
        }
    }
    Err("rejection sampling budget")
}

pub(super) fn draw(x: &Value) -> Result<Value> {
    let seed = x["seed"].as_str().ok_or("invalid seed")?;
    let mag = seed.strip_prefix('-').unwrap_or(seed);
    check(
        !mag.is_empty()
            && mag.bytes().all(|b| b.is_ascii_digit())
            && (seed == "0" || !mag.starts_with('0'))
            && (mag.len(), mag) <= (MAX_SEED.len(), MAX_SEED),
        "invalid seed",
    )?;
    qualified(&x["rule"])?;
    let nonempty = |s: &Value| s.as_str().is_some_and(|s| !s.is_empty());
    check(
        ["domain", "trigger", "site"]
            .iter()
            .all(|k| nonempty(&x[k])),
        "invalid draw address",
    )?;
    for b in x["bindings"].as_array().ok_or("unordered bindings")? {
        check(
            b.as_array().is_some_and(|v| v.len() == 3) && nonempty(&b[0]) && nonempty(&b[1]),
            "invalid draw binding",
        )?;
        int(&b[2], 1)?;
    }
    if !x["tick"].is_null() {
        int(&x["tick"], 0)?;
    }
    int(&x["index"], 0)?;
    let high = int(&x["high"], -LIMIT)?;
    let low = int(&x["low"], -LIMIT)?;
    check(high >= low, "empty interval")?;
    let mut data = Vec::new();
    frame(&mut data, b's', ALGORITHM.as_bytes());
    frame(&mut data, b'i', seed.as_bytes());
    for k in [
        "domain", "rule", "bindings", "tick", "trigger", "site", "index",
    ] {
        encode(&mut data, &x[k])?;
    }
    let mut key = Vec::new();
    frame(&mut key, b'l', &data);
    let offset = sample(&key, (high - low + 1) as u64, |input| {
        Sha256::digest(input).into()
    })?;
    Ok(
        json!({"algorithm": ALGORITHM, "digest": hex::encode(Sha256::digest(key)), "result": low + offset as i64}),
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rejection_and_retry_address() {
        let mut calls = 0;
        let result = sample(b"key", 6, |data| {
            let mut expected = b"key".to_vec();
            frame(&mut expected, b'i', calls.to_string().as_bytes());
            assert_eq!(data, expected);
            calls += 1;
            if calls == 1 {
                [255; 32]
            } else {
                [0; 32]
            }
        });
        assert_eq!(result, Ok(0));
        assert_eq!(calls, 2);
        assert_eq!(
            sample(&[], 6, |_| [255; 32]),
            Err("rejection sampling budget")
        );
        assert_eq!(sample(&[], 8, |_| [255; 32]), Ok(7));
    }
}
