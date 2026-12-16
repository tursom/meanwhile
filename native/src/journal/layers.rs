//! A receiver's retained precision and day counts are state, not page metadata.
//! The journal keeps immutable evidence separately for exact replay checks.
use crate::{cognition::experience::retention, Error, Result};
use crate::{settlement::MANIFEST, window::BucketWindow};
use serde::{Deserialize, Serialize};
use serde_json::{json, Map, Value};
use std::collections::{BTreeMap, BTreeSet};

pub(crate) const FORMAT: &str = "meanwhile.scopes/5";
pub(crate) const POLICY: &str = "@scope/retention/1";
const INVALID: Error = Error::Invalid("invalid retained observation");
const DAYS: BucketWindow = BucketWindow {
    width: 30,
    segments: 36,
};

pub(crate) fn enabled(value: &Value) -> bool {
    matches!(value.as_str(), Some(FORMAT | super::matters::FORMAT))
}

pub(crate) fn check_policy(private: &Value) -> Result<()> {
    if enabled(&private[MANIFEST]) {
        use sha2::{Digest, Sha256};
        // /5 and /6 share the frozen retention/1 policy (sorted compact UTF-8 JSON).
        let digest = Sha256::digest(serde_json::to_vec(&private[POLICY])?);
        if hex::encode(digest) != "c13d0e3f34958de4efde5b5d55098f756118c8d88afa09256bcab6ec454b4098"
        {
            return Err(Error::Invalid("unsupported retention policy"));
        }
    }
    Ok(())
}

enum Update {
    Accepted(String),
    Rehearsed(String),
}

pub(crate) fn initialize(private: &mut Value, state: &Value) -> Result<()> {
    if !enabled(&private[MANIFEST]) {
        return Ok(());
    }
    check_policy(private)?;
    let rows = private.as_object_mut().ok_or(INVALID)?;
    let mut initial = BTreeMap::<String, Vec<Update>>::new();
    for path in rows.keys().filter(|k| k.starts_with("@scope/actors/")) {
        if path.ends_with("/retained/1") {
            return Err(INVALID);
        }
        if let Some((root, _)) = path.split_once("/observations/rows/") {
            initial
                .entry(root.into())
                .or_default()
                .push(Update::Accepted(path.clone()));
        }
    }
    for (root, updates) in initial {
        reduce(rows, state, &root, updates)?;
    }
    Ok(())
}

pub(crate) fn publish(
    private: &mut Value,
    state: &Value,
    rehearsed: Vec<String>,
    accepted: &super::Accepted,
) -> Result<()> {
    if !enabled(&private[MANIFEST]) {
        return Ok(());
    }
    let rows = private.as_object_mut().ok_or(INVALID)?;
    let mut updates = BTreeMap::<String, Vec<Update>>::new();
    for path in rehearsed {
        let (root, _) = path.split_once("/observations/rows/").ok_or(INVALID)?;
        updates
            .entry(root.into())
            .or_default()
            .push(Update::Rehearsed(path));
    }
    for ((_, who), seq) in accepted {
        let root = super::actor(state, who)?;
        let path = format!("{root}observations/rows/{seq:020}");
        updates
            .entry(root.trim_end_matches('/').into())
            .or_default()
            .push(Update::Accepted(path));
    }
    for (root, changes) in updates {
        reduce(rows, state, &root, changes)?;
    }
    Ok(())
}

#[derive(Default, Serialize, Deserialize)]
struct Retained {
    active: BTreeMap<u64, Value>,
    days: BTreeMap<u64, BTreeMap<u64, u64>>,
    next_loss: Option<u64>,
}

fn number(value: &Value) -> Result<u64> {
    value.as_u64().ok_or(INVALID)
}

fn clock(row: &Value) -> Value {
    json!({"minute":row["minute"], "turn":row["turn"], "base":row["base"],
           "stability":row["stability"], "last_strengthened":row["last_strengthened"]})
}

fn topics(row: &Value, proxies: &Value, terms: &Value) -> Result<Value> {
    if !matches!(row["precision"].as_str(), Some("clear" | "self")) {
        return Ok(json!({}));
    }
    let mut result = Map::new();
    if let Some(ids) = row["cues"]["topic/1"].as_array() {
        for term in terms.as_array().ok_or(INVALID)? {
            let label = term.as_str().ok_or(INVALID)?;
            if let Some(id) = proxies.get(label).filter(|id| ids.contains(id)) {
                result.insert(label.into(), id.clone());
            }
        }
    }
    Ok(Value::Object(result))
}

fn trim(
    active: &mut BTreeMap<u64, Value>,
    scores: &BTreeMap<u64, i64>,
    policy: &Value,
) -> Result<()> {
    let mut order = active.keys().copied().collect::<Vec<_>>();
    order.sort_unstable_by_key(|seq| (scores[seq], active[seq]["minute"].as_u64(), *seq));
    let mut details = number(&policy["details"])?;
    let mut gists = number(&policy["gists"])?;
    for seq in order.into_iter().rev() {
        let item = active.get_mut(&seq).ok_or(INVALID)?;
        if item["detail"] == true && details > 0 {
            details -= 1;
        } else if gists > 0 && !item["topics"].as_object().ok_or(INVALID)?.is_empty() {
            item["detail"] = false.into();
            gists -= 1;
        } else {
            active.remove(&seq);
        }
    }
    Ok(())
}

// Inverse of the pinned /5 stepwise decay. Only crossing a detail boundary
// can create new competition for gist slots. Evaluate scores with the VM.
fn loss(item: &Value, policy: &Value) -> Result<u64> {
    let threshold = if item["detail"] == true {
        "vivid"
    } else {
        "gist"
    };
    let steps = number(&item["base"])?
        .checked_sub(number(&policy[threshold])?)
        .ok_or(INVALID)?
        + 1;
    steps
        .checked_mul(number(&item["stability"])?)
        .and_then(|v| v.checked_mul(1440))
        .and_then(|v| v.checked_add(item["last_strengthened"].as_u64()?))
        .ok_or(INVALID)
}

fn encode(mut local: Retained, policy: &Value) -> Result<Value> {
    local.next_loss = None;
    for item in local.active.values() {
        let at = loss(item, policy)?;
        local.next_loss = Some(at.min(local.next_loss.unwrap_or(at)));
    }
    Ok(serde_json::to_value(local)?)
}

fn advance(
    local: &mut Retained,
    policy: &Value,
    turn: i64,
    now: u64,
) -> Result<BTreeMap<u64, i64>> {
    DAYS.expire(&mut local.days, now / 1440);
    let vivid = policy["vivid"].as_i64().ok_or(INVALID)?;
    let gist = policy["gist"].as_i64().ok_or(INVALID)?;
    let mut points = BTreeSet::from([now]);
    for item in local.active.values().filter(|r| r["detail"] == true) {
        let at = loss(item, policy)?;
        if at < now {
            points.insert(at);
        }
    }
    let mut scores = BTreeMap::new();
    for at in points {
        for (&seq, item) in &mut local.active {
            let value = retention(policy, item, turn, at.try_into().map_err(|_| INVALID)?)
                .map_err(|_| INVALID)?;
            scores.insert(seq, value);
            if value < vivid {
                item["detail"] = false.into();
            }
        }
        local.active.retain(|seq, _| scores[seq] >= gist);
        trim(&mut local.active, &scores, policy)?;
    }
    Ok(scores)
}

pub(crate) fn forecast(input: &Value) -> Result<Value> {
    let mut local = serde_json::from_value(input["local"].clone())?;
    let policy = &input["policy"];
    advance(
        &mut local,
        policy,
        input["turn"].as_i64().ok_or(INVALID)?,
        number(&input["minute"])?,
    )?;
    encode(local, policy)
}

fn reduce(
    rows: &mut Map<String, Value>,
    state: &Value,
    root: &str,
    updates: Vec<Update>,
) -> Result<()> {
    let key = format!("{root}/retained/1");
    let mut local: Retained = rows
        .remove(&key)
        .map(serde_json::from_value)
        .transpose()?
        .unwrap_or_default();
    let policy = &rows[POLICY];
    let turn = state["tracking"]["turn"].as_i64().ok_or(INVALID)?;
    let now = number(&state["world"]["elapsed_minutes"])?;
    let today = now / 1440;
    let vivid = policy["vivid"].as_i64().ok_or(INVALID)?;
    let gist = policy["gist"].as_i64().ok_or(INVALID)?;
    let mut scores = advance(&mut local, policy, turn, now)?;
    let table = rows
        .get(&format!("{root}/recognition/topic/1"))
        .unwrap_or(&Value::Null);
    for update in updates {
        let (path, rehearsal) = match update {
            Update::Accepted(path) => (path, false),
            Update::Rehearsed(path) => (path, true),
        };
        let row = rows.get(&path).ok_or(INVALID)?;
        let seq = number(&row["seq"])?;
        let mut item = clock(row);
        let value = retention(policy, &item, turn, now.try_into().map_err(|_| INVALID)?)
            .map_err(|_| INVALID)?;
        if rehearsal {
            let old = local.active.get(&seq).ok_or(INVALID)?;
            item["topics"] = old["topics"].clone();
            item["detail"] = old["detail"].clone();
        } else {
            if row["precision"] == "clear" && row["role"] == "core.Witnessed" {
                if let Some(proxy) = row["cues"]["visual/1"].as_u64() {
                    let day = number(&row["minute"])? / 1440;
                    DAYS.add(&mut local.days, proxy, day, today)?;
                }
            }
            item["topics"] = topics(row, table, &policy["topics"])?;
            item["detail"] = (value >= vivid).into();
        }
        if !item["topics"].as_object().ok_or(INVALID)?.is_empty() {
            item["precision"] = row["precision"].clone();
            item["visual"] = row["cues"]["visual/1"].clone();
        }
        if value >= gist {
            scores.insert(seq, value);
            local.active.insert(seq, item);
            trim(&mut local.active, &scores, policy)?;
        }
    }
    rows.insert(key, encode(local, policy)?);
    Ok(())
}
