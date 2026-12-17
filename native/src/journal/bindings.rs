//! Object correspondences belong to a snapshot, not to the subject's graph.
//! Forward: scope/generation -> node -> typed target -> generation.
//! Reverse: target -> [[scope, generation, node], ...], maintained only here.
use super::{number, object};
use crate::{Error, Intent, Result};
use serde::Deserialize;
use serde_json::{json, Value};
use std::collections::{BTreeMap, BTreeSet};

pub(crate) const PREFIX: &str = "@engine/bindings/";
pub(crate) const INDEX: &str = "@engine/bindings/index";
const INVALID: Error = Error::Invalid("invalid epistemic binding");

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Patch {
    scope: String,
    generation: u64,
    bind: Edge,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Edge {
    node: String,
    target: String,
    generation: u64,
    remove: bool,
}

// Generation counters outlive their records. Match the live types in generations.py,
// not arbitrary keys or paths in a host-supplied snapshot.
fn record<'a>(state: &'a Value, target: &str) -> Option<&'a Value> {
    let (kind, id) = target.split_once(':')?;
    if id.is_empty() {
        return None;
    }
    let row = match kind {
        "character" => &state["characters"][id],
        "item" => &state["items"][id],
        "scene" => &state["scenes"][id],
        "passage" => &state["passages"][id],
        "relationship" => &state["relationships"][id],
        "facility" => {
            let (room, key) = id.split_once(':')?;
            &state["scenes"][room]["facilities"][key]
        }
        "node" => &state["graph"]["nodes"][id],
        "edge" => &state["graph"]["edges"][id],
        "event" => &state["graph"]["events"][id],
        _ => return None,
    };
    (!row.is_null()).then_some(row)
}

fn subject(state: &Value, private: &Value, who: &str, generation: u64, node: &str) -> bool {
    let graph = &private[format!("@subjective/{who}/{generation}/graph")];
    let entity = &graph["nodes"][node];
    generation > 0
        && !who.is_empty()
        && !who.contains('/')
        && state["characters"][who].is_object()
        && state["generations"][format!("character:{who}")] == generation
        && graph["cognition_policy"] == "v2_scoped_fidelity"
        && entity["kind"] == "subjective.Entity"
        && entity["seq"]
            .as_u64()
            .is_some_and(|n| node == format!("n{n}"))
}

fn remove(table: &mut Value, node: &str, target: &str) -> Result<()> {
    let rows = table.as_object_mut().ok_or(INVALID)?;
    let links = rows
        .get_mut(node)
        .and_then(Value::as_object_mut)
        .ok_or(INVALID)?;
    links.remove(target).ok_or(INVALID)?;
    if links.is_empty() {
        rows.remove(node);
    }
    // Keep an empty table authoritative: it must not re-enable a legacy resolver.
    Ok(())
}

fn publish(
    state: &Value,
    next: &Value,
    private: &Value,
    updated: &mut Value,
    intent: &Intent,
) -> Result<()> {
    let patch: Patch = serde_json::from_value(intent.payload.clone()).map_err(|_| INVALID)?;
    let (who, generation, edge) = (&patch.scope, patch.generation, &patch.bind);
    let (node, target) = (edge.node.as_str(), edge.target.as_str());
    let key = format!("{PREFIX}{who}/{generation}");
    let old = object(private)?;
    let new = object(updated)?;
    if !super::layers::enabled(&private[crate::settlement::MANIFEST])
        || !subject(state, private, who, generation, node)
        || !subject(next, updated, who, generation, node)
        || edge.generation == 0
        || state["generations"][target] != edge.generation
        || next["generations"][target] != edge.generation
        || record(state, target).is_none()
        || record(next, target) != record(state, target)
        || old
            .keys()
            .chain(new.keys())
            .any(|k| k != &key && old.get(k) != new.get(k))
    {
        return Err(INVALID);
    }

    let mut expected = private.get(&key).cloned().unwrap_or_else(|| json!({}));
    if edge.remove {
        if expected[node][target] != edge.generation {
            return Err(INVALID);
        }
        remove(&mut expected, node, target)?;
    } else {
        if expected[node].get(target).is_some() {
            return Err(INVALID);
        }
        expected[node][target] = edge.generation.into();
    }
    if updated[&key] != expected {
        return Err(INVALID);
    }

    let backlink = json!([who, generation, node]);
    if edge.remove {
        let rows = updated[INDEX][target].as_array_mut().ok_or(INVALID)?;
        let i = rows.iter().position(|r| *r == backlink).ok_or(INVALID)?;
        rows.remove(i);
        if rows.is_empty() {
            updated[INDEX]
                .as_object_mut()
                .ok_or(INVALID)?
                .remove(target);
        }
    } else if let Some(rows) = updated[INDEX][target].as_array_mut() {
        rows.push(backlink);
    } else {
        updated[INDEX][target] = json!([backlink]);
    }
    Ok(())
}

struct Placement<'a> {
    state: &'a Value,
    owners: BTreeMap<&'a str, &'a str>,
}

fn snapshot(state: &Value, items: bool) -> Placement<'_> {
    let mut owners = BTreeMap::new();
    if let Some(people) = state["characters"].as_object().filter(|_| items) {
        for (who, person) in people {
            if let Some(items) = person["inventory"].as_array() {
                for item in items.iter().filter_map(Value::as_str) {
                    owners.insert(item, who.as_str());
                }
            }
        }
    }
    Placement { state, owners }
}

fn relocated(a: &Value, b: &Value) -> bool {
    ["scene", "anchor", "covered_by"]
        .iter()
        .any(|&k| a[k] != b[k])
}

// A queue can transfer an object away and back in one world publication.
fn intermediate_moves(next: &Value) -> BTreeSet<String> {
    let mut moved = BTreeSet::new();
    let Some(outcomes) = next["turn"]["outcomes"].as_array() else {
        return moved;
    };
    for outcome in outcomes {
        let Some(effects) = outcome["effects"].as_array() else {
            continue;
        };
        for effect in effects {
            let Some(owner) = effect["owner"].as_str() else {
                continue;
            };
            let (a, b) = (&effect["before"], &effect["after"]);
            match effect["field"].as_str() {
                Some("inventory") => {
                    let ids = |v: &Value| -> BTreeSet<String> {
                        v.as_array()
                            .into_iter()
                            .flatten()
                            .filter_map(Value::as_str)
                            .map(str::to_owned)
                            .collect()
                    };
                    for id in ids(a).symmetric_difference(&ids(b)) {
                        moved.insert(format!("item:{id}"));
                    }
                }
                Some("spatial") if relocated(a, b) => {
                    moved.insert(owner.into());
                }
                Some("location" | "owner") if a != b => {
                    moved.insert(owner.into());
                }
                _ => (),
            }
        }
    }
    moved
}

// An item travels with its enclosing containers and carrier. A hand slot or
// inventory order change, on the other hand, does not change its owner.
fn changed(before: &Placement, after: &Placement, target: &str, moved: &BTreeSet<String>) -> bool {
    let mut current = target.to_owned();
    let mut seen = BTreeSet::new();
    loop {
        let (Some(a), Some(b)) = (
            record(before.state, &current),
            record(after.state, &current),
        ) else {
            return true;
        };
        if moved.contains(&current)
            || before.state["generations"][&current] != after.state["generations"][&current]
            || a["location"] != b["location"]
            || a["owner"] != b["owner"]
            || relocated(&a["spatial"], &b["spatial"])
        {
            return true;
        }
        let Some(item) = current.strip_prefix("item:") else {
            return false;
        };
        let owner = before.owners.get(item);
        if owner != after.owners.get(item) || !seen.insert(item.to_owned()) {
            return true;
        }
        if let Some(who) = owner {
            current = format!("character:{who}");
        } else if let Some(parent) = a["location"]["target"].as_str() {
            current = format!("item:{parent}");
        } else {
            return false;
        }
    }
}

fn detach(
    state: &Value,
    next: &Value,
    private: &Value,
    updated: &mut Value,
    play: bool,
) -> Result<()> {
    let index = object(&private[INDEX])?;
    let items = index.keys().any(|k| k.starts_with("item:"));
    let (before, after) = (snapshot(state, items), snapshot(next, items));
    let intermediate = if play {
        intermediate_moves(next)
    } else {
        BTreeSet::new()
    };
    for (target, links) in index {
        let moved = changed(&before, &after, target, &intermediate);
        let rows = links.as_array().ok_or(INVALID)?;
        let mut kept = Vec::new();
        for row in rows {
            let who = row[0].as_str().ok_or(INVALID)?;
            let generation = row[1].as_u64().ok_or(INVALID)?;
            let node = row[2].as_str().ok_or(INVALID)?;
            if moved || !subject(next, updated, who, generation, node) {
                let key = format!("{PREFIX}{who}/{generation}");
                let prior_gen = number(&private[&key][node][target])?;
                updated[format!("{PREFIX}detached/{who}/{generation}")][node][target] =
                    json!({"status":"detached", "generation":prior_gen});
                remove(&mut updated[key], node, target)?;
            } else {
                kept.push(row);
            }
        }
        if kept.is_empty() {
            updated[INDEX]
                .as_object_mut()
                .ok_or(INVALID)?
                .remove(target);
        } else if kept.len() != rows.len() {
            updated[INDEX][target] = json!(kept);
        }
    }
    Ok(())
}

pub(crate) fn refresh(
    state: &Value,
    next: &Value,
    private: &Value,
    updated: &mut Value,
    intent: &crate::Intent,
) -> crate::Result<()> {
    if intent.kind == "subjective.patch" && intent.payload.get("bind").is_some() {
        publish(state, next, private, updated, intent)?;
    } else {
        let old = object(private)?;
        let new = object(updated)?;
        if old
            .keys()
            .chain(new.keys())
            .any(|k| k.starts_with(PREFIX) && old.get(k) != new.get(k))
        {
            return Err(INVALID);
        }
        if old.contains_key(INDEX) {
            let play = matches!(
                intent.kind.as_str(),
                "play" | "play.matters" | "play.cognition"
            );
            detach(state, next, private, updated, play)?;
        }
    }
    if updated[INDEX]
        .as_object()
        .is_some_and(|index| index.is_empty())
    {
        updated.as_object_mut().ok_or(INVALID)?.remove(INDEX);
    }
    Ok(())
}
