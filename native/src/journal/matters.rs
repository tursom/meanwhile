//! Trusted annotations on accepted action receipts. Never infer terms from prose.
use super::{actor, number, Accepted};
use crate::{contributions, settlement::MANIFEST, Error, Result};
use serde::Deserialize;
use serde_json::{json, Value};
use std::collections::BTreeMap;

pub(crate) const FORMAT: &str = "meanwhile.scopes/6";
const INVALID: Error = Error::Invalid("invalid matter evidence");

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Evidence {
    action: String,
    subject: String,
    key: String,
    revision: u64,
    change: Change,
}

#[derive(Deserialize)]
#[serde(tag = "op", rename_all = "snake_case", deny_unknown_fields)]
enum Change {
    Confirm {
        item: String,
        due: Option<u64>,
        expires: Option<u64>,
    },
    Dispute {},
    Cancel {},
    Fulfill {},
}

fn endpoint(action: &Value, role: &str) -> Result<Value> {
    let id = action["roles"][role].as_str().ok_or(INVALID)?;
    let gen = number(&action["generations"][role])?;
    Ok(json!([id, gen]))
}

fn transferred(action: &Value, item: &str) -> Result<bool> {
    let effects = action["effects"].as_array().ok_or(INVALID)?;
    for (role, giving) in [("actor", true), ("recipient", false)] {
        let effect = effects
            .iter()
            .find(|e| e["owner"] == action["roles"][role] && e["field"] == "inventory")
            .ok_or(INVALID)?;
        let has = |field: &str| -> Result<bool> {
            Ok(effect[field]
                .as_array()
                .ok_or(INVALID)?
                .iter()
                .any(|v| v == item))
        };
        if has("before")? != giving || has("after")? == giving {
            return Ok(false);
        }
    }
    Ok(true)
}

fn update(
    state: &Value,
    private: &mut Value,
    action: &Value,
    witnesses: &Value,
    seq: u64,
    input: Evidence,
) -> Result<()> {
    let root = actor(state, &input.subject)?;
    let observation = &private[format!("{root}observations/rows/{seq:020}")];
    let proxy = number(&observation["cues"]["visual/1"])?;
    let at = number(&action["at"])?;
    let give = matches!(input.change, Change::Fulfill {});
    let sender = endpoint(action, "actor")?;
    let other = endpoint(action, if give { "recipient" } else { "addressee" })?;
    let who = format!("character:{}", input.subject);
    let subject = json!([who, state["generations"][&who]]);
    if sender == other
        || (subject != sender && subject != other)
        || observation["subject"] != input.subject
    {
        return Err(INVALID);
    }
    if give {
        if action["type"] != "inventory.Give" || observation["source"] != "inventory.Give" {
            return Err(INVALID);
        }
    } else if action["type"] != "speech.LocalSpokenV1"
        || observation["precision"] != if subject == sender { "self" } else { "clear" }
    {
        return Err(INVALID);
    }
    let path = format!("{root}matters/1");
    if private.get(&path).is_none() {
        private[&path] = json!({});
    }
    let book = private[&path].as_object_mut().ok_or(INVALID)?;
    if let Change::Confirm { item, due, expires } = input.change {
        if input.revision != 0
            || book.contains_key(&input.key)
            || book.len() >= 256
            || expires.is_some_and(|end| end <= at || due.is_some_and(|d| d >= end))
        {
            return Err(INVALID);
        }
        // The trusted link selects the item. Require its label in the granted
        // utterance, never use an unseen inventory to supply a missing label.
        let witness = &witnesses[&input.action][&item];
        let label = witness["name"].as_str().ok_or(INVALID)?;
        if label.trim().is_empty()
            || witness["at"] != at
            || state["items"][&item]["name"] != label
            || label.len() > 192
            || !action["params"]["words"]
                .as_str()
                .ok_or(INVALID)?
                .contains(label)
        {
            return Err(INVALID);
        }
        let item_ref = format!("item:{item}");
        let generation = number(&witness["generation"])?;
        if generation == 0 || state["generations"][&item_ref] != generation {
            return Err(INVALID);
        }
        book.insert(input.key, json!({"seq":seq, "revision":1, "status":"open", "proxy":proxy,
            "giver":sender, "recipient":other, "direction":if subject == sender {"give"} else {"receive"},
            "item":[item_ref,generation], "label":label, "due":due, "expires":expires}));
        return Ok(());
    }
    let matter = book.get_mut(&input.key).ok_or(INVALID)?;
    let forward = matter["giver"] == sender && matter["recipient"] == other;
    let reverse = matter["giver"] == other && matter["recipient"] == sender;
    if !(forward || reverse)
        || matter["proxy"] != proxy
        || matter["revision"] != input.revision
        || !matches!(matter["status"].as_str(), Some("open" | "disputed"))
        || matter["expires"].as_u64().is_some_and(|end| at >= end)
    {
        return Err(INVALID);
    }
    matter["status"] = match input.change {
        Change::Dispute {} if matter["status"] == "open" => "disputed",
        Change::Cancel {} => "cancelled",
        Change::Fulfill {}
            if forward
                && matter["status"] == "open"
                && matter["item"] == endpoint(action, "item")?
                && transferred(
                    action,
                    matter["item"][0]
                        .as_str()
                        .and_then(|s| s.strip_prefix("item:"))
                        .ok_or(INVALID)?,
                )? =>
        {
            "fulfilled"
        }
        _ => return Err(INVALID),
    }
    .into();
    matter["revision"] = super::increment(input.revision)?.into();
    matter["decision"] = seq.into();
    Ok(())
}

pub(crate) fn apply(
    evidence: &Value,
    witnesses: &Value,
    state: &Value,
    private: &mut Value,
    accepted: &Accepted,
) -> Result<()> {
    let entries = evidence.as_array().ok_or(INVALID)?;
    if private[MANIFEST] != FORMAT || !(1..=64).contains(&entries.len()) {
        return Err(INVALID);
    }
    let outcomes = state["turn"]["outcomes"].as_array().ok_or(INVALID)?;
    let mut batch = contributions::Batch::default();
    let mut seen = BTreeMap::new();
    let mut ordered = Vec::new();
    for entry in entries {
        let input: Evidence = serde_json::from_value(entry.clone())?;
        if input.key.trim().is_empty() || input.key.len() > 96 {
            return Err(INVALID);
        }
        let ordinal = outcomes
            .iter()
            .position(|a| a["id"] == input.action)
            .ok_or(INVALID)?;
        let seq = *accepted
            .get(&(ordinal as u64, input.subject.clone()))
            .ok_or(INVALID)?;
        let scope = actor(state, &input.subject)?;
        let key = format!("{scope}matters/1/{seq}");
        if batch.accept(&key, seen.get(&key), entry)? {
            seen.insert(key, entry.clone());
            ordered.push((ordinal, seq, input));
        }
    }
    ordered.sort_by_key(|row| row.0);
    for (ordinal, seq, input) in ordered {
        update(state, private, &outcomes[ordinal], witnesses, seq, input)?;
    }
    Ok(())
}
