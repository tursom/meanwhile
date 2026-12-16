//! Branch-local lifecycle operators on projections of a validated snapshot.
use serde_json::{json, Value as V};
use std::collections::{BTreeMap, BTreeSet};

mod gc;
mod property;

type Set = BTreeSet<String>;
type Links = BTreeMap<String, Set>;
type Output = Result<V, String>;

pub fn run(input: &V) -> Result<V, String> {
    match input["op"].as_str() {
        Some("sync") => sync(input, false),
        Some("update") => sync(input, true),
        Some("deadline") => deadline(&input["life"], &input["stamp"], text(&input["unit"])?),
        Some("due") => due(input),
        Some("prepare") => gc::prepare(input),
        Some("protect") => gc::protect(input),
        Some("collect") => gc::collect(input),
        Some("invalidate") => gc::invalidate(input),
        Some("property_sync") => property::apply(input, false),
        Some("expire") => property::apply(input, true),
        _ => Err("未知生命周期操作".into()),
    }
}

fn text(v: &V) -> Result<&str, String> {
    v.as_str().ok_or_else(|| "生命周期字段无效".into())
}

fn number(v: &V) -> Result<u64, String> {
    v.as_u64().ok_or_else(|| "生命周期时钟无效".into())
}

fn fields(v: &V) -> impl Iterator<Item = (&String, &V)> {
    v.as_object().into_iter().flatten()
}

fn rows(v: &V) -> impl Iterator<Item = &V> {
    v.as_array().into_iter().flatten()
}

fn strings(v: &V) -> Set {
    rows(v).filter_map(V::as_str).map(String::from).collect()
}

fn deadline(life: &V, stamp: &V, unit: &str) -> Output {
    let span = &life[format!("{unit}s")];
    if span.is_null() {
        return Ok(V::Null);
    }
    let anchor = if life["policy"] == "idle" {
        "active"
    } else {
        "created"
    };
    let base = number(&stamp[format!("{anchor}_{unit}")])?;
    Ok(json!(base
        .checked_add(number(span)?)
        .ok_or("生命周期时钟无效")?))
}

fn due(i: &V) -> Output {
    let mut result = json!({});
    for (key, life) in fields(&i["lives"]) {
        let stamp = &i["stamps"][key];
        if stamp.is_null() {
            continue;
        }
        if stamp["ended"] == true {
            result[key] = json!("scope");
            continue;
        }
        for unit in ["turn", "minute"] {
            if let Some(end) = deadline(life, stamp, unit)?.as_u64() {
                if number(&i[unit])? >= end {
                    result[key] = json!(format!("{unit}s"));
                    break;
                }
            }
        }
    }
    Ok(result)
}

fn touches(i: &V) -> Result<Set, String> {
    let mut touched = strings(&i["touch"]);
    let unknown: Vec<_> = touched
        .iter()
        .filter(|r| i["current"].get(*r).is_none())
        .map(|r| format!("'{r}'"))
        .collect();
    if !unknown.is_empty() {
        return Err(format!("未知互动对象：[{}]", unknown.join(", ")));
    }
    for (key, entry) in fields(&i["current"]) {
        let before = &i["old"][key];
        if before == entry {
            continue;
        }
        // A countdown changing inside an item is not interaction with the item.
        if let Some(id) = key.strip_prefix("item:") {
            if !before.is_null()
                && i["edits"][id].get("extensions").is_none()
                && fields(entry).all(|(k, v)| k == "extensions" || before[k] == *v)
            {
                continue;
            }
        }
        touched.insert(key.clone());
        if key.starts_with("edge:") && entry["enabled"] == true {
            for side in ["source", "target"] {
                touched.insert(text(&entry[side])?.into());
            }
        }
    }
    for (who, now) in fields(&i["people"]) {
        let old = &i["prior"][who];
        for field in ["hands", "inventory"] {
            let keys = |person: &V| -> Set {
                if field == "inventory" {
                    strings(&person[field])
                } else {
                    fields(&person[field])
                        .filter_map(|(_, v)| v.as_str().map(String::from))
                        .collect()
                }
            };
            touched.extend(
                keys(old)
                    .symmetric_difference(&keys(now))
                    .map(|k| format!("item:{k}")),
            );
        }
    }
    Ok(touched)
}

fn sync(i: &V, update: bool) -> Output {
    let turn = number(&i["turn"])?;
    let minute = number(&i["minute"])?;
    let touched = if update { touches(i)? } else { Set::new() };
    let scopes = strings(&i["end_scopes"]);
    let scenes = strings(&i["scenes"]);
    let mut stamps = json!({});
    for (key, record) in fields(if update { &i["current"] } else { &i["lives"] }) {
        let life = if update { &record["lifecycle"] } else { record };
        if life.is_null() || life["policy"] == "permanent" {
            continue;
        }
        let prior = &i["old"][key];
        let fresh = i["stamps"][key].is_null() || (!prior.is_null() && prior["lifecycle"] != *life);
        if let Some(scene) = life["detail"]["scene"].as_str() {
            if !scenes.contains(scene) && (fresh || !key.starts_with("item:")) {
                return Err(format!("{key} 降级场景不存在"));
            }
        }
        let mut stamp = if fresh {
            json!({"created_turn":turn,"active_turn":turn,"created_minute":minute,"active_minute":minute,"ended":false})
        } else {
            i["stamps"][key].clone()
        };
        for (unit, now) in [("turn", turn), ("minute", minute)] {
            let created = number(&stamp[format!("created_{unit}")])?;
            let active = number(&stamp[format!("active_{unit}")])?;
            if created > active || active > now {
                return Err(format!("{key} 生命周期时钟无效"));
            }
            if touched.contains(key) {
                stamp[format!("active_{unit}")] = json!(now);
            }
        }
        if life["scope"].as_str().is_some_and(|s| scopes.contains(s)) {
            stamp["ended"] = json!(true);
        }
        stamps[key] = stamp;
    }
    Ok(stamps)
}
