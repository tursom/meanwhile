use super::{rows, text, Output, V};
use serde_json::json;
use std::cmp::Ordering;
use std::collections::{HashMap, HashSet};

// Registry integers are unbounded. The host encodes them as canonical decimal
// strings so neither JSON's float fallback nor a machine word limits a field.
fn parts(s: &str) -> Result<(bool, &str), String> {
    let digits = s.strip_prefix('-').unwrap_or(s);
    if digits.is_empty() || !digits.bytes().all(|b| b.is_ascii_digit()) {
        return Err("图属性要求整数".into());
    }
    Ok((s.starts_with('-'), digits))
}

fn compare(a: &str, b: &str) -> Result<Ordering, String> {
    let (neg_a, a) = parts(a)?;
    let (neg_b, b) = parts(b)?;
    let order = (a.len(), a).cmp(&(b.len(), b));
    Ok(neg_b
        .cmp(&neg_a)
        .then(if neg_a { order.reverse() } else { order }))
}

fn add(a: &str, b: &str) -> Result<String, String> {
    let (mut negative, mut a) = parts(a)?;
    let (other, mut b) = parts(b)?;
    let subtract = negative != other;
    if (a.len(), a) < (b.len(), b) {
        std::mem::swap(&mut a, &mut b);
        negative = other;
    }
    let mut rhs = b.bytes().rev();
    let mut carry = 0i16;
    let mut digits = Vec::with_capacity(a.len() + 2);
    for x in a.bytes().rev() {
        let y = i16::from(rhs.next().unwrap_or(b'0') - b'0');
        let digit = i16::from(x - b'0') + carry + if subtract { -y } else { y };
        carry = digit.div_euclid(10);
        digits.push(b'0' + digit.rem_euclid(10) as u8);
    }
    if carry > 0 {
        digits.push(b'1');
    }
    while digits.last() == Some(&b'0') {
        digits.pop();
    }
    if digits.is_empty() {
        return Ok("0".into());
    }
    if negative {
        digits.push(b'-');
    }
    Ok(digits.into_iter().rev().map(char::from).collect())
}

fn adjust(slot: &V, delta: &str, clamp: bool) -> Result<String, String> {
    let mut value = add(text(&slot["before"])?, delta)?;
    for (bound, outside) in [("min", Ordering::Less), ("max", Ordering::Greater)] {
        if let Some(limit) = slot[bound].as_str() {
            if compare(&value, limit)? == outside {
                if !clamp {
                    return Err(format!("{} 超出范围", text(&slot["type"])?));
                }
                value = limit.to_owned();
            }
        }
    }
    Ok(value)
}

// Declarations are opaque model bindings. Return the merged, ordered slots,
// not a round-tripped copy of every property and nested declaration.
fn merge(group: &str, table: &V) -> Output {
    let old = rows(&table["keys"])?;
    let mut order = old.iter().map(text).collect::<Result<Vec<_>, _>>()?;
    let existing: HashSet<_> = order.iter().copied().collect();
    let mut edits = HashMap::new();
    for row in rows(&table["edits"])? {
        let key = text(&row[0])?;
        let replace = row[1].as_bool().ok_or("图声明无效")?;
        if !existing.contains(key) {
            if !replace {
                return Err(format!("图中不存在 {group}.{key}"));
            }
            order.push(key);
        }
        edits.insert(key, replace);
    }
    Ok(V::Array(
        order
            .into_iter()
            .filter_map(|key| match edits.get(key) {
                Some(false) => None,
                replacement => Some(json!([key, replacement.is_some()])),
            })
            .collect(),
    ))
}

pub(super) fn apply(i: &V) -> Output {
    let mut writes = Vec::new();
    for edit in rows(&i["properties"])? {
        let value = match text(&edit["op"])? {
            "set" => edit["value"].clone(),
            "increase" => V::String(adjust(edit, text(&edit["value"])?, false)?),
            "decrease" => V::String(adjust(edit, &format!("-{}", text(&edit["value"])?), false)?),
            _ => return Err("类型不支持该增减操作".into()),
        };
        writes.push(value);
    }
    let mut tables = json!({});
    for (group, table) in i["tables"].as_object().ok_or("图声明无效")? {
        tables[group] = merge(group, table)?;
    }
    Ok(json!({"writes":writes, "tables":tables}))
}

pub(super) fn settle(i: &V) -> Output {
    rows(&i["properties"])?
        .iter()
        .map(|slot| adjust(slot, text(&slot["delta"])?, true).map(V::String))
        .collect::<Result<Vec<_>, _>>()
        .map(V::Array)
}
