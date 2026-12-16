//! Plan only from static claims. A callback can invalidate a later binding, so
//! the host checks generations and raises each conflict at its dispatch point.

use super::add;
use serde::Deserialize;
use serde_json::{json, Value};
use std::collections::{BTreeMap, HashSet};

type Slot<'a> = (&'a str, &'a str);
// due, slot (None for an action), manual write to that slot
type Entry<'a> = (u64, Option<Slot<'a>>, bool);

#[derive(Deserialize)]
struct Dispatch<'a> {
    now: u64,
    #[serde(borrow)]
    edits: Vec<(&'a str, bool)>,
    scenes: Vec<Entry<'a>>,
    named: BTreeMap<&'a str, Entry<'a>>,
    computed: Vec<Slot<'a>>,
    effects: Vec<Slot<'a>>,
}

pub(super) fn dispatch(input: &Value) -> Result<Value, String> {
    let mut plan = Dispatch::deserialize(input).map_err(|e| e.to_string())?;
    let mut cancelled = Vec::new();
    for (key, cancel) in plan.edits {
        if cancel {
            if plan.named.remove(key).is_none() {
                return Err(format!("没有待取消的定时任务：{key}"));
            }
            cancelled.push(key);
        } else if plan.named.contains_key(key) {
            return Err(format!("定时任务 ID 重复：{key}"));
        }
    }
    cancelled.sort_unstable();

    // Stable minute sort: scene indices first, then named timers in ID order.
    let mut due = Vec::new();
    let mut keep = Vec::new();
    for (i, entry) in plan.scenes.into_iter().enumerate() {
        if entry.0 <= plan.now {
            due.push((entry, 0, Value::from(i)));
        } else {
            keep.push(i);
        }
    }
    for (key, entry) in plan.named {
        if entry.0 <= plan.now {
            due.push((entry, 1, Value::from(key)));
        }
    }
    if due.is_empty() {
        return Ok(json!({"cancelled": cancelled, "order": []}));
    }
    due.sort_by_key(|((at, _, _), _, _)| *at);
    let mut rules: HashSet<_> = plan.computed.into_iter().collect();
    let mut characters = HashSet::new();
    for (owner, field) in plan.effects {
        if owner == "world" || owner.contains(':') {
            rules.insert((owner, field));
        } else {
            characters.insert((owner, field));
        }
    }
    let mut seen = HashSet::new();
    let mut order = Vec::with_capacity(due.len());
    for ((at, slot, manual), named, key) in due {
        let conflict = slot.is_some_and(|(owner, field)| {
            manual
                || rules.contains(&(owner, field))
                || owner
                    .strip_prefix("character:")
                    .is_some_and(|id| characters.contains(&(id, field)))
                || !seen.insert((at, owner, field))
        });
        order.push(json!([at, named, key, conflict]));
    }
    Ok(json!({"cancelled":cancelled, "order":order, "keep":keep}))
}

#[derive(Deserialize)]
struct Validation<'a> {
    now: u64,
    #[serde(borrow)]
    tasks: Vec<(&'a str, u64, Option<Slot<'a>>)>,
}

pub(super) fn validate(input: &Value) -> Result<Value, String> {
    let plan = Validation::deserialize(input).map_err(|e| e.to_string())?;
    let mut seen = HashSet::new();
    for (key, due, slot) in plan.tasks {
        // Earlier tasks must still pass the host's type and permission checks.
        if due <= plan.now {
            return Ok(json!({key: format!("定时任务已到期：{key}")}));
        }
        if slot.is_some_and(|slot| !seen.insert((due, slot))) {
            return Ok(json!({key: format!("定时任务冲突：{key}")}));
        }
    }
    Ok(json!({}))
}

pub(super) fn deadlines(input: &Value) -> Result<Value, String> {
    let now = input["now"].as_u64().ok_or("无效累计分钟")?;
    let after = input["after"].as_object().ok_or("无效定时任务")?;
    let mut result = serde_json::Map::new();
    for (key, delay) in after {
        let minutes = delay
            .as_u64()
            .filter(|n| *n > 0)
            .ok_or("无效定时任务期限")?;
        result.insert(key.clone(), add(now, minutes)?.into());
    }
    Ok(Value::Object(result))
}
