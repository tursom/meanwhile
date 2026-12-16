use super::*;

pub(super) type Ident<'a> = (&'a str, &'a str, &'a Value);

pub(super) struct Flow {
    key: String,
    pub p: i128,
    pub q: i128,
    pub rem: i128,
}

impl Flow {
    pub fn new(
        state: &Object,
        (id, node, generation): Ident,
        c: &Change,
        numerator: i64,
    ) -> Result<Self> {
        let denominator = int(&c.value[1])?;
        if denominator <= 0 {
            return Err("rate denominator must be positive".into());
        }
        let (mut a, mut b) = (numerator.abs(), denominator);
        while b != 0 {
            (a, b) = (b, a % b)
        }
        let p = (numerator / a) as i128;
        let q = (denominator / a) as i128;
        let key = encode(&(id, node, generation, &c.key, p.signum()))?;
        let mut rem = 0;
        if let Some(saved) = state.get(&key) {
            let r = int(&saved[0])? as i128;
            let d = int(&saved[1])? as i128;
            if array(saved)?.len() != 2 || r < 0 || r >= d || (r * q) % d != 0 {
                return Err("inexact rate remainder".into());
            }
            rem = r * q / d;
        }
        Ok(Self { key, p, q, rem })
    }
}

pub(super) fn linear(
    state: &mut Object,
    ident: Ident,
    c: &Change,
    old: i64,
    numerator: i64,
    ticks: i64,
) -> Result<Value> {
    if !(c.minimum..=c.maximum).contains(&old) {
        return Err("invalid linear initial value".into());
    }
    if numerator == 0 {
        return Ok(0.into());
    }
    let Flow { key, p, q, rem } = Flow::new(state, ident, c, numerator)?;
    let total = rem + ticks as i128 * p.abs();
    let (mut amount, mut rem) = (total / q, total % q);
    if c.clamp_low && p < 0 || c.clamp_high && p > 0 {
        let room = if p < 0 {
            old as i128 - c.minimum as i128
        } else {
            c.maximum as i128 - old as i128
        };
        if amount >= room {
            amount = room;
            rem = 0
        }
    }
    if rem > 0 {
        state.insert(key, json!([rem as i64, q as i64]));
    } else {
        state.remove(&key);
    }
    // A displacement can be wider than LIMIT between two legal endpoints.
    Ok(Value::from(
        i64::try_from(amount * p.signum()).map_err(|_| OVERFLOW)?,
    ))
}

pub(super) type Proposal<'a> = (&'a Change, Value, usize);

pub(super) fn merge(
    old: &Value,
    writes: &[Proposal],
    losers: &mut BTreeSet<usize>,
) -> Result<Value> {
    let (first, v, _) = writes.first().ok_or("missing proposal")?;
    let policy = match first.merge.as_str() {
        "exclusive" if writes.len() != 1 => return Err("exclusive write conflict".into()),
        "exclusive" => match first.op.as_str() {
            "add" | "linear" => "sum",
            op => op,
        },
        policy => policy,
    };
    let value = match policy {
        "sum" => {
            let mut total = int(old)? as i128;
            for (c, v, _) in writes {
                total += if c.op == "linear" {
                    v.as_i64().ok_or(OVERFLOW)?
                } else {
                    int(v)?
                } as i128;
            }
            exact(total)?
        }
        "multiply" => {
            // Once out of range only a later zero can bring the product back.
            let mut product = int(old)? as i128;
            for (_, v, _) in writes {
                product = product.saturating_mul(int(v)? as i128)
            }
            exact(product)?
        }
        "min" | "max" => {
            let mut best = int(v)?;
            for (_, v, _) in writes {
                let n = int(v)?;
                best = if policy == "min" {
                    best.min(n)
                } else {
                    best.max(n)
                }
            }
            Value::from(best)
        }
        "union" => {
            let mut set = BTreeSet::new();
            for (_, v, _) in writes {
                for x in v.as_array().ok_or("union expects sets")? {
                    set.insert(text(x)?);
                }
                if set.len() > 256 {
                    return Err("invalid set".into());
                }
            }
            json!(set)
        }
        "priority" => {
            let (best, winner, _) = writes
                .iter()
                .max_by_key(|w| w.0.priority)
                .ok_or("missing proposal")?;
            for (c, v, site) in writes {
                if c.priority != best.priority {
                    losers.insert(*site);
                } else if winner != v {
                    return Err("priority tie".into());
                }
            }
            winner.clone()
        }
        "set" => v.clone(),
        _ => return Err("unknown merge policy".into()),
    };
    if !same_type(old, &value) {
        return Err("property type mismatch".into());
    }
    valid(&value)?;
    Ok(value)
}
