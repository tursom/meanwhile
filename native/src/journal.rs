//! Derive actor-local event accounts and queue indexes from the fixed baseline.
//! Events have a logical delivery order independent of dictionary encoding.
use crate::{cognition, contributions, Error, Result};
use serde::Deserialize;
use serde_json::{json, Map, Value};
use std::collections::{BTreeMap, BTreeSet};

pub(crate) mod layers;
mod local;
pub(crate) mod matters;
pub(crate) type Accepted = BTreeMap<(u64, String), u64>;
pub(crate) use local::{local_header, mark_unbound, UNBOUND};

#[derive(Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Journal {
    channel: [i64; 2],
    visual_version: Option<u8>,
    #[serde(alias = "speech", alias = "observations")]
    deliveries: Vec<Delivery>,
    #[serde(default)]
    pub(crate) matter_witnesses: Value,
    events: Vec<String>,
}

#[derive(Clone, Deserialize)]
#[serde(deny_unknown_fields)]
struct Delivery {
    source: Source,
    audience: Map<String, Value>,
}

#[derive(Clone, Deserialize)]
#[serde(rename_all = "snake_case")]
enum Source {
    Action(String),
    // Only a trusted host can request revalidation of a prior local contribution.
    Event(u64),
}

pub(crate) mod activity;
pub(crate) mod bindings;
pub(crate) mod domains;

// Pinned with the native build, never accepted from an action proposal.
fn authorized_facets(features: &Value, visual: bool) -> Result<bool> {
    static SCHEMA: std::sync::LazyLock<Value> = std::sync::LazyLock::new(|| {
        serde_json::from_str(include_str!(
            "../../engine/domains/communication_facets.json"
        ))
        .expect("invalid communication schema")
    });
    let payload = object(features)?;
    Ok(!payload.is_empty()
        && payload.iter().all(|(key, value)| {
            let spec = &SCHEMA[key];
            (spec[0] == "auditory" || (visual && spec[0] == "visual"))
                && spec[3]
                    .as_array()
                    .is_some_and(|allowed| allowed.contains(value))
        }))
}

fn immutable(row: &Value) -> [&Value; 8] {
    [
        "subject",
        "minute",
        "role",
        "summary",
        "precision",
        "source",
        "cues",
        "facets",
    ]
    .map(|k| &row[k])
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

fn add_cues(
    rows: &mut Map<String, Value>,
    root: &str,
    observation: &Value,
    account: &mut Value,
    replay: bool,
) -> Result<()> {
    let Some(features) = observation.get("context_cues") else {
        return Ok(());
    };
    for (kind, values) in object(features)? {
        if !matches!(kind.as_str(), "item/1" | "place/1" | "topic/1")
            || (kind == "topic/1" && observation["precision"] == "muffled")
        {
            return Err(Error::Invalid("invalid context cue"));
        }
        let table = format!("{root}recognition/{kind}");
        if replay && !rows.contains_key(&table) {
            return Err(Error::Invalid("conflicting contribution replay"));
        }
        let proxies = rows
            .entry(table)
            .or_insert_with(|| json!({}))
            .as_object_mut()
            .ok_or(Error::Invalid("invalid context proxies"))?;
        let mut ids = BTreeSet::new();
        for value in values.as_array().ok_or(Error::Invalid("invalid cue set"))? {
            let mark = value
                .as_str()
                .filter(|s| !s.trim().is_empty() && s.chars().count() <= 360)
                .ok_or(Error::Invalid("invalid cue value"))?;
            let next = proxies.len();
            if replay && !proxies.contains_key(mark) {
                return Err(Error::Invalid("conflicting contribution replay"));
            }
            ids.insert(number(proxies.entry(mark).or_insert(json!(next)))?);
        }
        account["cues"][kind] = json!(ids);
    }
    Ok(())
}

// Only actor-local observation numbers go in the rebuildable postings.
fn index_observation(rows: &mut Map<String, Value>, root: &str, seq: u64) -> Result<()> {
    let base = format!("{root}cues/1/");
    let watermark = format!("{base}next");
    let mut start = seq;
    if rows.get(&watermark).and_then(Value::as_u64) != Some(seq) {
        if seq > 0 {
            rows.retain(|key, _| !key.starts_with(&base));
        }
        start = 0;
    }
    for n in start..=seq {
        let path = format!("{root}observations/rows/{n:020}");
        let Some(cues) = rows.get(&path).ok_or(Error::Missing)?.get("cues").cloned() else {
            continue;
        };
        for (kind, value) in object(&cues)? {
            let ids = match value {
                Value::Array(list) => list.as_slice(),
                _ => std::slice::from_ref(value), // visual/1 predates multi-cue observations
            };
            for id in ids {
                rows.entry(format!("{base}{kind}/{}", number(id)?))
                    .or_insert_with(|| json!([]))
                    .as_array_mut()
                    .ok_or(Error::Invalid("invalid cue postings"))?
                    .push(json!(n));
            }
        }
    }
    rows.insert(watermark, json!(increment(seq)?));
    Ok(())
}

impl Journal {
    // Resolve each local action against its actual execution position. Separate
    // delivery paths for the same outcome deliberately share one occurrence.
    fn sources(&self, before: &Value, after: &Value) -> Result<BTreeMap<String, usize>> {
        let turn = &after["turn"];
        let outcomes = turn["outcomes"].as_array().ok_or(Error::Missing)?;
        let mut result = BTreeMap::new();
        for (i, outcome) in outcomes.iter().enumerate() {
            let id = outcome["id"].as_str().ok_or(Error::Missing)?;
            if result.insert(id.to_owned(), i).is_some() {
                return Err(Error::Invalid("duplicate outcome"));
            }
        }
        let mut observed = BTreeSet::new();
        let mut reach = BTreeMap::new();
        for delivery in &self.deliveries {
            let Source::Action(id) = &delivery.source else {
                continue;
            };
            let ordinal = *result
                .get(id)
                .ok_or(Error::Invalid("unknown observation source"))?;
            let outcome = &outcomes[ordinal];
            if !delivery.audience.is_empty() {
                observed.insert(ordinal);
            }
            for (who, item) in &delivery.audience {
                // Enriched replies precede the continuation's movement or door edits.
                if let Some(features) = item.get("facets") {
                    let actor = outcome["roles"]["actor"]
                        .as_str()
                        .and_then(|s| s.strip_prefix("character:"))
                        .ok_or(Error::Missing)?;
                    let source = before["characters"][actor]["spatial"]["scene"]
                        .as_str()
                        .ok_or(Error::Missing)?;
                    let listener = &before["characters"][who];
                    let room = listener["spatial"]["scene"]
                        .as_str()
                        .ok_or(Error::Missing)?;
                    let senses = &before["components"][format!("character:{who}")]
                        ["play.SensoryDeprivation"];
                    let voice = &before["components"][format!("character:{actor}")]
                        ["play.SensoryDeprivation"]["speech"];
                    if !reach.contains_key(source) {
                        reach.insert(source, activity::sound(before, source)?);
                    }
                    let visual = room == source
                        && item.get("visual_mark").is_some()
                        && senses["sight"].as_str().unwrap_or("open") == "open";
                    if actor == who
                        || voice.as_str().unwrap_or("open") != "open"
                        || senses["sound"].as_str().unwrap_or("open") != "open"
                        || !reach[source].get(room).is_some_and(|gain| *gain >= 0.5)
                        || !["perception.Local", "cognition.Memory"].iter().all(|c| {
                            listener["capabilities"]
                                .as_array()
                                .is_some_and(|values| values.iter().any(|v| v == *c))
                        })
                        || !authorized_facets(features, visual)?
                    {
                        return Err(Error::Invalid(
                            "unreachable or invalid communication facets",
                        ));
                    }
                }
                if item["precision"] == "self"
                    && (outcome["roles"]["actor"] != format!("character:{who}")
                        || outcome["generations"]["actor"] != item["generation"])
                {
                    return Err(Error::Invalid("speech subject is not the speaker"));
                }
                let kind = item
                    .get("source")
                    .map_or(Some("speech.LocalSpokenV1"), Value::as_str);
                if kind.is_none()
                    || kind != outcome["type"].as_str()
                    || item["minute"] != outcome["at"]
                {
                    return Err(Error::Invalid("observation source mismatch"));
                }
            }
        }
        if let Some(links) = turn["graph"].get("event_sources") {
            for (label, action) in object(links)? {
                let id = action.as_str().ok_or(Error::Missing)?;
                let ordinal = result
                    .get(id)
                    .ok_or(Error::Invalid("unknown event source"))?;
                if !observed.remove(ordinal)
                    || before["graph"]["events"].get(label).is_some()
                    || after["graph"]["events"].get(label).is_none()
                    || turn["graph"]["events"].get(label).is_none()
                {
                    return Err(Error::Invalid("invalid or duplicate event source"));
                }
            }
        }
        Ok(result)
    }

    pub(crate) fn apply(
        self,
        before: &Value,
        after: &Value,
        private: &mut Value,
        save_id: &str,
        node: u64,
    ) -> Result<Accepted> {
        let mut accepted = Accepted::new();
        if !matches!(self.visual_version, None | Some(1 | 2 | 3)) {
            return Err(Error::Invalid("unsupported visual cue version"));
        }
        let ordinals = self.sources(before, after)?;
        let links = &after["turn"]["graph"]["event_sources"];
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
            rows.remove(&format!("@scope/event_sources/{seq:020}"));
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
            let source_key = format!("@scope/event_sources/{seq:020}");
            if let Some(action) = links.get(&id) {
                let ordinal = ordinals
                    .get(action.as_str().ok_or(Error::Missing)?)
                    .ok_or(Error::Missing)?;
                let origin = json!({"save_id":save_id,"node":node,"ordinal":ordinal});
                if rows.insert(source_key.clone(), origin).is_some() {
                    return Err(Error::Invalid("event source already bound"));
                }
            }
            if rows.contains_key(&source_key)
                && (["participants", "witnesses"]
                    .iter()
                    .any(|field| event[field].as_array().is_none_or(|v| !v.is_empty()))
                    || !object(&event["perspectives"])?.is_empty())
            {
                return Err(Error::Invalid("已关联动作的客观事件不能追加受众或个人视角"));
            }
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
        let mut batch = contributions::Batch::default();
        for delivery in self.deliveries {
            let (origin, historical) = match delivery.source {
                Source::Action(id) => (
                    json!({"save_id":save_id,"node":node,"ordinal":ordinals[&id]}),
                    false,
                ),
                Source::Event(seq) => {
                    let source = rows
                        .get(&format!("@scope/event_sources/{seq:020}"))
                        .ok_or(Error::Invalid("unknown prior observation source"))?;
                    (source.clone(), true)
                }
            };
            for (who, observation) in &delivery.audience {
                let root = actor(after, who)?;
                if after["generations"][format!("character:{who}")] != observation["generation"] {
                    return Err(Error::Invalid("stale observation endpoint"));
                }
                let counter = format!("{root}observations/next");
                let next = rows.get(&counter).map(number).transpose()?.unwrap_or(0);
                let generation = number(&observation["generation"])?;
                let ingress = format!("@scope/ingress/{who}/{generation}/{origin}");
                let prior = rows.get(&ingress).map(number).transpose()?;
                if historical && prior.is_none() {
                    return Err(Error::Invalid("no prior contribution for recipient"));
                }
                let seq = prior.unwrap_or(next);
                let local = json!({"id":who,"gen":generation});
                let identity = contributions::Identity {
                    scope: &local,
                    target: &local,
                    slot: "observations",
                    receipt: seq,
                    event: "observed",
                    rule: "local_observation",
                    version: 1,
                    site: "ingest",
                };
                let key = format!("{root}contributions/1/{}", identity.key()?);
                let path = format!("{root}observations/rows/{seq:020}");
                if let Some(receipt) = prior {
                    if receipt >= next
                        || rows.get(&key).and_then(Value::as_u64) != prior
                        || !rows.contains_key(&path)
                    {
                        return Err(Error::Invalid("inconsistent contribution reference"));
                    }
                }
                let mut evidence = json!({"subject":who,"seq":seq,"turn":turn,"minute":observation["minute"],
                    "channel":self.channel});
                if let Some(source) = observation.get("source") {
                    evidence["op"] = "observation".into();
                    evidence["source"] = source.clone();
                    evidence["summary"] = observation["summary"].clone();
                } else {
                    evidence["op"] = "speech".into();
                    evidence["words"] = observation["words"].clone();
                    evidence["precision"] = observation["precision"].clone();
                }
                let mut account = cognition::run(&evidence).map_err(Error::Execution)?;
                if let Some(facets) = observation.get("facets") {
                    if historical
                        || observation["precision"] != "clear"
                        || observation.get("source").is_some()
                    {
                        return Err(Error::Invalid("invalid perceived speech facets"));
                    }
                    account["facets"] = facets.clone();
                }
                if let Some(value) = observation.get("visual_mark") {
                    let mark = value
                        .as_str()
                        .filter(|s| !s.trim().is_empty() && s.chars().count() <= 360)
                        .ok_or(Error::Invalid("invalid visual feature"))?;
                    if self.visual_version.is_none()
                        || (observation["precision"] != "clear"
                            && !(self.visual_version == Some(3)
                                && observation["precision"] == "self")
                            && observation["source"] != "inventory.Give")
                    {
                        return Err(Error::Invalid("unattributable observation"));
                    }
                    // The first local observation number is the proxy, never a world ID.
                    let table = format!("{root}recognition/visual/1");
                    if prior.is_some() && rows.get(&table).and_then(|p| p.get(mark)).is_none() {
                        return Err(Error::Invalid("conflicting contribution replay"));
                    }
                    let proxies = rows
                        .entry(table)
                        .or_insert_with(|| json!({}))
                        .as_object_mut()
                        .ok_or(Error::Invalid("invalid visual proxies"))?;
                    let proxy = number(proxies.entry(mark).or_insert(json!(seq)))?;
                    account["cues"] = json!({"visual/1":proxy});
                }
                if matches!(self.visual_version, Some(2 | 3)) {
                    add_cues(rows, &root, observation, &mut account, prior.is_some())?;
                } else if observation.get("context_cues").is_some() {
                    return Err(Error::Invalid("missing context cue version"));
                }
                let old = prior.map(|_| immutable(&rows[&path]));
                if !batch.accept(&key, old.as_ref(), &immutable(&account))? {
                    continue;
                }
                if rows.insert(ingress, json!(seq)).is_some()
                    || rows.insert(key, json!(seq)).is_some()
                    || rows.insert(path, account).is_some()
                {
                    return Err(Error::Invalid("observation sequence collision"));
                }
                if !crate::recall::indexed(&rows[crate::settlement::MANIFEST]) {
                    rows.insert(
                        crate::settlement::MANIFEST.into(),
                        crate::settlement::CONTRIBUTION_FORMAT.into(),
                    );
                }
                if matches!(self.visual_version, Some(2 | 3)) {
                    index_observation(rows, &root, seq)?;
                }
                rows.insert(counter, increment(seq)?.into());
                if !historical && layers::enabled(&rows[crate::settlement::MANIFEST]) {
                    accepted.insert((number(&origin["ordinal"])?, who.clone()), seq);
                }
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
        Ok(accepted)
    }
}
