//! Derive actor-local event accounts and queue indexes from the fixed baseline.
//! Events have a logical delivery order independent of dictionary encoding.
use crate::{cognition, Error, Result};
use serde::Deserialize;
use serde_json::{json, Map, Value};
use std::collections::BTreeSet;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Journal {
    channel: [i64; 2],
    speech: Vec<Value>,
    events: Vec<String>,
}

fn object(v: &Value) -> Result<&Map<String, Value>> {
    v.as_object().ok_or(Error::Invalid("invalid journal table"))
}
fn number(v: &Value) -> Result<u64> {
    v.as_u64().ok_or(Error::Invalid("invalid journal counter"))
}
fn increment(n: u64) -> Result<u64> {
    n.checked_add(1)
        .ok_or(Error::Invalid("journal counter overflow"))
}
fn actor(after: &Value, who: &str) -> Result<String> {
    let generation = number(&after["generations"][format!("character:{who}")])?;
    if generation == 0
        || who.is_empty()
        || who.contains('/')
        || after["characters"].get(who).is_none()
    {
        return Err(Error::Invalid("invalid journal subject"));
    }
    Ok(format!("@scope/actors/{who}/{generation}/"))
}

fn summary<'a>(event: &'a Value, who: &str) -> &'a Value {
    event["perspectives"].get(who).unwrap_or(&event["summary"])
}

fn role(event: &Value, who: &str) -> Option<bool> {
    ["participants", "witnesses"]
        .iter()
        .find(|name| {
            event[**name]
                .as_array()
                .is_some_and(|list| list.iter().any(|w| w == who))
        })
        .map(|name| *name == "participants")
}

impl Journal {
    pub(crate) fn apply(self, before: &Value, after: &Value, private: &mut Value) -> Result<()> {
        let rows = private
            .as_object_mut()
            .ok_or(Error::Invalid("invalid journal"))?;
        let mut serial = number(rows.get("$serial").ok_or(Error::Missing)?)?;
        let turn = number(&after["tracking"]["turn"])?;
        let minute = number(&after["world"]["elapsed_minutes"])?;
        let previous = object(&before["graph"]["events"])?;
        let current = object(&after["graph"]["events"])?;
        if self.events.len() != current.len()
            || self.events.iter().collect::<BTreeSet<_>>().len() != current.len()
        {
            return Err(Error::Invalid("invalid event order"));
        }
        for id in previous.keys().filter(|k| !current.contains_key(*k)) {
            let row = rows.remove(&format!("events/{id}")).ok_or(Error::Missing)?;
            let seq = number(&row[0])?;
            if rows
                .remove(&format!("@order/{seq:020}"))
                .as_ref()
                .and_then(Value::as_str)
                != Some(id)
            {
                return Err(Error::Invalid("event index mismatch"));
            }
            // Never remove the historical account of an observer.
        }
        for id in self.events {
            let event = current.get(&id).ok_or(Error::Missing)?;
            let old = previous.get(&id);
            if old == Some(event) {
                continue;
            }
            let key = format!("events/{id}");
            let seq = if old.is_some() {
                number(&rows.get(&key).ok_or(Error::Missing)?[0])?
            } else {
                let seq = serial;
                serial = increment(serial)?;
                if rows
                    .insert(format!("@order/{seq:020}"), json!(id))
                    .is_some()
                {
                    return Err(Error::Invalid("event sequence collision"));
                }
                seq
            };
            rows.insert(key, json!([seq, event]));
            let mut subjects = BTreeSet::new();
            for name in ["participants", "witnesses"] {
                let participated = name == "participants";
                for subject in event[name]
                    .as_array()
                    .ok_or(Error::Invalid("invalid audience"))?
                {
                    let who = subject.as_str().ok_or(Error::Invalid("invalid subject"))?;
                    if !subjects.insert(who) {
                        return Err(Error::Invalid("duplicate subject"));
                    }
                    let account = summary(event, who);
                    if old.is_some_and(|v| {
                        role(v, who) == Some(participated) && summary(v, who) == account
                    }) {
                        continue;
                    }
                    let path = format!("{}episodes/{seq:020}", actor(after, who)?);
                    let evidence = json!({"op":"encode","subject":who,"event":id,"seq":seq,"participated":participated,
                        "summary":account,"imported":false,"turn":turn,"minute":minute,"channel":self.channel});
                    rows.insert(path, cognition::run(&evidence).map_err(Error::Execution)?);
                }
            }
        }
        for audience in self.speech {
            for (who, observation) in object(&audience)? {
                let root = actor(after, who)?;
                if after["generations"][format!("character:{who}")] != observation["generation"] {
                    return Err(Error::Invalid("stale speech endpoint"));
                }
                let counter = format!("{root}observations/next");
                let seq = rows.get(&counter).map(number).transpose()?.unwrap_or(0);
                let path = format!("{root}observations/rows/{seq:020}");
                let evidence = json!({"op":"speech","subject":who,"seq":seq,"turn":turn,"minute":observation["minute"],
                    "words":observation["words"],"precision":observation["precision"],"channel":self.channel});
                if rows
                    .insert(path, cognition::run(&evidence).map_err(Error::Execution)?)
                    .is_some()
                {
                    return Err(Error::Invalid("speech sequence collision"));
                }
                rows.insert(counter, increment(seq)?.into());
            }
        }
        if before["pending"] != after["pending"] {
            rows.retain(|k, _| !k.starts_with("@due/"));
            for task in after["pending"]
                .as_array()
                .ok_or(Error::Invalid("invalid task queue"))?
            {
                let due = number(&task["due"])?.to_string();
                rows.insert(
                    format!("@due/{:05}/{due}/{serial:020}", due.len()),
                    task.clone(),
                );
                serial = increment(serial)?;
            }
        }
        rows.insert("$serial".into(), serial.into());
        Ok(())
    }
}
