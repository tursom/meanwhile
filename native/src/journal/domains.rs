//! A book is a detached validation view, never a second stored copy of an activity.
use crate::{settlement::COGNITION, Error, Result};
use serde_json::{json, Value};
use std::collections::BTreeSet;

pub(crate) const CATALOG: &str = "@engine/activity/catalog";
const INTENTIONS: &str = "@engine/activity/intentions";
const INVALID: Error = Error::Invalid("protected activity graph");

pub(crate) fn hydrate(state: &Value, private: &mut Value) -> Result<()> {
    let Some(mut book) = private.get(CATALOG).cloned() else {
        return Ok(());
    };
    if !book.is_object()
        || !private[COGNITION].is_object()
        || private[COGNITION].get("activity").is_some()
    {
        return Err(INVALID);
    }
    book["entities"] = state["graph"]
        .get("activities")
        .cloned()
        .unwrap_or_else(|| json!({}));
    private[COGNITION]["activity"] = book;
    Ok(())
}

pub(crate) fn publish(
    state: &Value,
    next: &mut Value,
    private: &mut Value,
    updated: &mut Value,
) -> Result<()> {
    for key in [CATALOG, INTENTIONS] {
        if private.get(key) != updated.get(key) {
            return Err(INVALID);
        }
    }
    for field in ["activities", "activity_facets"] {
        if state["graph"].get(field) != next["graph"].get(field) {
            return Err(INVALID);
        }
    }
    for (key, prior) in private.as_object().ok_or(INVALID)? {
        let Some(id) = key
            .strip_prefix("@subjective/")
            .and_then(|s| s.strip_suffix("/audit"))
        else {
            continue;
        };
        let audit = format!("@engine/audit/{id}");
        if updated.get(key) != Some(prior) || private.get(&audit).is_some_and(|v| v != prior) {
            return Err(Error::Invalid("conflicting historical audit"));
        }
        let rows = updated.as_object_mut().ok_or(INVALID)?;
        rows.remove(key);
        rows.entry(audit).or_insert_with(|| prior.clone());
    }
    let Some(mut book) = updated[COGNITION].get("activity").cloned() else {
        return Ok(());
    };
    if book.get("spec").is_none() {
        return Ok(());
    }
    let entities = book
        .as_object_mut()
        .ok_or(INVALID)?
        .remove("entities")
        .ok_or(INVALID)?;
    let prior = &private[COGNITION]["activity"];
    for (id, a) in entities.as_object().ok_or(INVALID)? {
        if prior["entities"].get(id).is_some() {
            continue;
        }
        let who = a["actor"].as_str().ok_or(INVALID)?;
        let gen = a["gen"].as_u64().ok_or(INVALID)?;
        let graph = &updated[format!("@subjective/{who}/{gen}/graph")];
        if let Some(reference) = graph["activity_plan"].get("intention_ref").cloned() {
            let node = &graph["nodes"][reference.as_str().ok_or(INVALID)?];
            if node["kind"] != "subjective.Intention" {
                return Err(INVALID);
            }
            updated[INTENTIONS][id] = json!({"scope":who,"generation":gen,"node":reference});
        }
    }
    // Several receivers can share one physical emission. Keep the audience and
    // proprioceptive feedback entirely outside the world graph.
    let mut seen = BTreeSet::new();
    let mut emitted = Vec::new();
    for (receiver, rows) in book["signals"].as_object().ok_or(INVALID)? {
        let skip = prior["signals"][receiver].as_array().map_or(0, Vec::len);
        for row in rows.as_array().ok_or(INVALID)?.iter().skip(skip) {
            let code = row["type"].as_str().ok_or(INVALID)?;
            if book["spec"]["signals"][code]["channel"] != "self" && seen.insert(row.to_string()) {
                emitted.push(row.clone());
            }
        }
    }
    if !emitted.is_empty() {
        let graph = next["graph"].as_object_mut().ok_or(INVALID)?;
        graph
            .entry("activity_facets")
            .or_insert_with(|| json!([]))
            .as_array_mut()
            .ok_or(INVALID)?
            .extend(emitted);
    }
    if !entities.as_object().ok_or(INVALID)?.is_empty() {
        next["graph"]["activities"] = entities;
    }
    // Restore the original physical baseline before calculating the edit trie.
    if private.get(CATALOG).is_some() {
        private[COGNITION]
            .as_object_mut()
            .ok_or(INVALID)?
            .remove("activity");
    }
    updated[COGNITION]
        .as_object_mut()
        .ok_or(INVALID)?
        .remove("activity");
    updated[CATALOG] = book;
    Ok(())
}
