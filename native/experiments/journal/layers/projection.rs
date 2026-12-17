//! D10: fixed native window over ephemeral, receipt-bound precision projections.
//! Only compiled for unit tests. No request supplies the plan, fields or output.
use super::witness::{Check, ROOT, SOURCES, SUBJECT};
use super::*;
use crate::journal::{actor, Accepted};
use sha2::{Digest, Sha256};
use std::sync::OnceLock;

mod effect;

pub(crate) const ARTIFACT: &str = "scope/program/artifact";
const RULE: &str = "trial/precision-window/3";
const OUTPUT: &str = "scope/program/precision-journals";
const LIMIT: usize = 32;
const REJECT: Error = Error::Invalid("invalid required precision projection");

// Python recompiles the approved v8 slice and checks this artifact for drift.
fn compiled() -> &'static Value {
    static SLICE: OnceLock<Value> = OnceLock::new();
    SLICE.get_or_init(|| serde_json::from_str(include_str!("precision_window.json")).unwrap())
}

fn binding() -> Value {
    let digest = Sha256::digest(serde_json::to_vec(compiled()).unwrap());
    json!({"trial":RULE,"root":ROOT,"sources":SOURCES,"policy":POLICY,
           "slice":hex::encode(digest)})
}

pub(crate) fn authorize(parent: &Value, granted: bool) -> Result<bool> {
    let mounted = parent[ARTIFACT] == RULE;
    if mounted && !granted {
        return Err(Error::Invalid("precision projection revoked"));
    }
    Ok(mounted)
}

pub(crate) enum Probe {
    Assertion(Check),
    Window(Batch),
}

pub(crate) struct Batch {
    receipts: Vec<u64>,
    frames: Vec<Value>,
}

pub(crate) fn bind(
    check: Option<Check>,
    parent: &Value,
    rows: &Value,
    state: &Value,
    accepted: &Accepted,
    save: &str,
    node: u64,
) -> Result<Option<Probe>> {
    if parent[ARTIFACT] != RULE {
        return check
            .map(|c| {
                c.bind(rows, state, accepted, save, node)
                    .map(Probe::Assertion)
            })
            .transpose();
    }
    if check.is_some()
        || parent[MANIFEST] != crate::journal::matters::FORMAT
        || parent["scope/program/meta"]["bindings"] != binding()
        || actor(state, SUBJECT)? != format!("{ROOT}/")
        || !parent[OUTPUT].is_object()
        || rows[OUTPUT] != parent[OUTPUT]
        || parent[format!("{ROOT}/recognition/topic/1")]["房租"] != 0
    {
        return Err(REJECT);
    }
    check_policy(parent)?;
    // Grant only this closed set of pre-reception and current-receipt reads.
    if compiled()["sources"]
        != json!({"left":{"before_detail":SOURCES[0]},
        "right":{"before_detail":SOURCES[1]},"clear":{"received":"clear_witness"},
        "topic":{"received":"topic","proxy":0}})
    {
        return Err(REJECT);
    }
    // This trial admits only batches of speech with mandatory listener coverage.
    // A muffled delivery is an actual sample, not a missing delivery.
    let actions = state["turn"]["outcomes"].as_array().ok_or(REJECT)?;
    if !(1..=LIMIT).contains(&actions.len()) {
        return Err(REJECT);
    }
    let counter = format!("{ROOT}/observations/next");
    let start = number(&parent[&counter])?;
    if start <= SOURCES[1] || start.checked_add(actions.len() as u64) != rows[&counter].as_u64() {
        return Err(REJECT);
    }
    let mut receipts = Vec::with_capacity(actions.len());
    for (i, action) in actions.iter().enumerate() {
        let seq = start + i as u64;
        if action["type"] != "speech.LocalSpokenV1"
            || accepted.get(&(i as u64, SUBJECT.into())) != Some(&seq)
        {
            return Err(REJECT);
        }
        receipts.push(seq);
    }
    Ok(Some(Probe::Window(Batch {
        receipts,
        frames: vec![],
    })))
}

impl Probe {
    pub(super) fn before(
        &mut self,
        root: &str,
        seq: u64,
        local: &Retained,
        row: &Value,
    ) -> Result<()> {
        let batch = match self {
            Self::Assertion(check) => return check.before(root, seq, local),
            Self::Window(batch) => batch,
        };
        if root != ROOT {
            return Ok(());
        }
        if batch.receipts.get(batch.frames.len()) != Some(&seq) || row["subject"] != SUBJECT {
            return Err(REJECT);
        }
        let [left, right] =
            SOURCES.map(|i| local.active.get(&i).is_some_and(|v| v["detail"] == true));
        let topic = row["cues"]["topic/1"]
            .as_array()
            .is_some_and(|ids| ids.iter().any(|v| v == 0));
        let clear = row["precision"] == "clear" && row["role"] == "core.Witnessed";
        batch
            .frames
            .push(json!({"left":left,"right":right,"clear":clear,"topic":topic}));
        Ok(())
    }

    pub(super) fn finish(self, rows: &mut Map<String, Value>) -> Result<()> {
        let batch = match self {
            Self::Assertion(check) => return check.finish(),
            Self::Window(batch) => batch,
        };
        if batch.frames.len() != batch.receipts.len() {
            return Err(REJECT);
        }
        let result = run_window(batch.frames)?;
        append(
            &compiled()["effect"],
            &result,
            rows.get_mut(OUTPUT).ok_or(REJECT)?,
        )
    }
}

// D12 supports just the verified one-seat, one-field journal effect.
fn append(effect: &Value, result: &Value, journals: &mut Value) -> Result<()> {
    let target = effect["append_to"].as_str().ok_or(REJECT)?;
    let limit = number(&effect["max_entries"])?;
    if target != "f4"
        || effect["fields"] != json!(["f3"])
        || !(1..=32).contains(&limit)
        || journals
            .as_object()
            .ok_or(REJECT)?
            .keys()
            .any(|k| k != target)
    {
        return Err(REJECT);
    }
    let count = match journals.get(target) {
        None => 0,
        Some(entries) => entries.as_array().ok_or(REJECT)?.len() as u64,
    };
    if count > limit {
        return Err(REJECT);
    }
    let fields = match result["accepted"].as_array().ok_or(REJECT)?.as_slice() {
        [] => return Ok(()),
        [report] => &report["fields"],
        _ => return Err(REJECT),
    };
    if fields.as_object().ok_or(REJECT)?.len() != 1 || !fields["f3"].is_boolean() {
        return Err(REJECT);
    }
    let guard = crate::Plan::compile(&effect["guard_ast"]).map_err(Error::Execution)?;
    if guard.run(fields).map_err(Error::Execution)? != true {
        return Ok(());
    }
    if count == limit {
        return Err(Error::Invalid("frame journal full"));
    }
    let entries = journals
        .as_object_mut()
        .ok_or(REJECT)?
        .entry(target)
        .or_insert_with(|| json!([]));
    entries.as_array_mut().ok_or(REJECT)?.push(json!({
        "logical_event":format!("frame:{count}"), "at":null, "result":fields
    }));
    Ok(())
}

fn run_window(frames: Vec<Value>) -> Result<Value> {
    evaluate(compiled(), frames)
}

fn evaluate(slice: &Value, frames: Vec<Value>) -> Result<Value> {
    if slice["boundary"] != "accepted_batch" || !(1..=LIMIT).contains(&frames.len()) {
        return Err(REJECT);
    }
    let inputs = slice["inputs"].as_object().ok_or(REJECT)?;
    let mut candidates = Vec::with_capacity(frames.len());
    for frame in frames {
        let source = frame.as_object().ok_or(REJECT)?;
        if source.keys().ne(inputs.keys()) {
            return Err(REJECT);
        }
        let mut fields = Map::new();
        for (name, slot) in inputs {
            let value = source[name].as_bool().ok_or(REJECT)?;
            fields.insert(slot.as_str().ok_or(REJECT)?.into(), value.into());
        }
        candidates.push(json!([0, fields, {}]));
    }
    let mut window = slice["window"].clone();
    window["candidates"] = candidates.into();
    crate::cognition::run(&window).map_err(Error::Execution)
}

use super::witness::{intent, opening_on, settle, settle_at};
use crate::{Engine, WorldStore};

fn installed(artifact: &str) -> Result<Engine> {
    install_on(Engine::memory(), 128, artifact)
}

fn install_on(db: Engine, count: u64, artifact: &str) -> Result<Engine> {
    let mut db = opening_on(db, count, [100, 100], |rows| {
        rows[ARTIFACT] = artifact.into();
        rows["scope/program/meta"] = json!({"bindings":binding(),
            "programs_cid":RULE,"scopes":[{"id":SUBJECT,"gen":1}]});
        rows[OUTPUT] = json!({});
    })?;
    db.activity_grant = true;
    Ok(db)
}

fn mounted() -> Result<Engine> {
    installed(RULE)
}

fn cue(data: &mut Value, i: usize) {
    data["journal"]["deliveries"][i]["audience"][SUBJECT]["words"] = json!("房租");
    data["journal"]["deliveries"][i]["audience"][SUBJECT]["context_cues"] =
        json!({"topic/1":["房租"]});
}

fn journals(db: &mut Engine, node: u64) -> Result<Value> {
    db.request(json!({"op":"read","node":node,"section":"private","path":[OUTPUT]}))
}

fn result(db: &mut Engine) -> Result<bool> {
    let rows = journals(db, 1)?;
    if rows == json!({}) {
        return Ok(false);
    }
    assert_eq!(
        rows,
        json!({"f4":[{"logical_event":"frame:0","at":null,"result":{"f3":true}}]})
    );
    Ok(true)
}

fn frame(bits: u8) -> Value {
    json!({"left":bits & 8 != 0, "right":bits & 4 != 0, "clear":bits & 2 != 0, "topic":bits & 1 != 0})
}

#[test]
fn compiled_slice_matches_every_single_and_ordered_pair() -> Result<()> {
    let miss = json!({"accepted":[], "free":1, "held":[]});
    let hit = json!({"accepted":[{"fields":{"f3":true},"score":1,"level":"l0","cost":1}],
                     "free":0, "held":[]});
    for a in 0..16 {
        assert_eq!(
            &run_window(vec![frame(a)])?,
            if a == 15 { &hit } else { &miss }
        );
        for b in 0..16 {
            let expected = if a == 15 || b == 15 { &hit } else { &miss };
            assert_eq!(&run_window(vec![frame(a), frame(b)])?, expected, "{a}, {b}");
        }
    }
    Ok(())
}

#[test]
fn compiled_budget_and_boundary_are_enforced() -> Result<()> {
    let mut slice = compiled().clone();
    let bytes = serde_json::to_vec(&json!({"f3":true}))?.len();
    slice["window"]["plans"][0]["limits"]["max_bytes"] = bytes.into();
    assert_eq!(evaluate(&slice, vec![frame(15)])?["free"], 0);
    slice["window"]["plans"][0]["limits"]["max_bytes"] = (bytes - 1).into();
    assert!(evaluate(&slice, vec![frame(15)]).is_err());
    assert_eq!(evaluate(&slice, vec![frame(0)])?["free"], 1);
    slice["boundary"] = "per_receipt".into();
    assert!(evaluate(&slice, vec![frame(0)]).is_err());
    Ok(())
}

#[test]
fn closed_batch_rejects_even_bad_losers() -> Result<()> {
    let hit = frame(15);
    let mut extra = frame(0);
    extra["origin"] = "actor".into();
    let mut mistyped = frame(0);
    mistyped["topic"] = 1.into();
    for invalid in [
        vec![],
        vec![hit.clone(), extra],
        vec![hit.clone(), mistyped],
        vec![hit.clone(), json!({})],
        vec![frame(0); LIMIT + 1],
    ] {
        assert!(run_window(invalid).is_err());
    }
    let mut full = vec![frame(0); LIMIT];
    assert_eq!(run_window(full.clone())?["free"], 1);
    full[LIMIT - 1] = hit;
    assert_eq!(run_window(full)?["free"], 0);
    Ok(())
}

#[test]
fn intermediate_frames_are_not_persisted() -> Result<()> {
    let mut active = mounted()?;
    let mut control = installed("trial/control")?;
    let hit = settle(&mut active, 0, None, false, |data| cue(data, 0))?;
    let plain = settle(&mut control, 0, None, false, |data| cue(data, 0))?;
    assert_eq!(hit, plain);
    assert_eq!(result(&mut active)?, true);
    assert_eq!(result(&mut control)?, false);
    let read = json!({"op":"read","node":1,"section":"private"});
    let mut rows = active.request(read.clone())?;
    rows[OUTPUT] = json!({});
    rows[ARTIFACT] = "trial/control".into();
    assert_eq!(rows, control.request(read)?);
    Ok(())
}

#[test]
fn incomplete_or_invalid_frames_never_write_a_result() {
    for frames in [vec![], vec![json!({"topic":true})]] {
        let probe = Probe::Window(Batch {
            receipts: vec![128],
            frames,
        });
        let mut rows = Map::new();
        assert!(probe.finish(&mut rows).is_err());
        assert!(rows.is_empty());
    }
}

#[test]
fn exact_same_final_precision_different_window_decision() -> Result<()> {
    let mut early = mounted()?;
    let mut late = mounted()?;
    let left = settle(&mut early, 0, None, false, |data| cue(data, 0))?;
    let right = settle(&mut late, 0, None, false, |data| cue(data, 1))?;
    assert_eq!(left, right);
    assert_eq!(result(&mut early)?, true);
    assert_eq!(result(&mut late)?, false);
    let precision = |db: &mut Engine| -> Result<BTreeMap<String, bool>> {
        let active = db.request(json!({"op":"read","node":1,"section":"private",
            "path":[format!("{ROOT}/retained/1"),"active"]}))?;
        Ok(active
            .as_object()
            .unwrap()
            .iter()
            .map(|(k, v)| (k.clone(), v["detail"].as_bool().unwrap()))
            .collect())
    };
    assert_eq!(precision(&mut early)?, precision(&mut late)?);
    Ok(())
}

#[test]
fn projection_is_mandatory_and_host_cannot_choose_the_result() -> Result<()> {
    let mut db = mounted()?;
    let before = db.request(json!({"op":"info"}))?;
    let faults: [fn(&mut Value); 4] = [
        |data| {
            data["journal"]["deliveries"][0]["audience"]
                .as_object_mut()
                .unwrap()
                .remove(SUBJECT);
        },
        |data| {
            data["journal"]["deliveries"]
                .as_array_mut()
                .unwrap()
                .reverse()
        },
        |data| {
            data["private"][OUTPUT] =
                json!({"f4":[{"logical_event":"frame:0","at":null,"result":{"f3":true}}]})
        },
        |data| {
            data["private"].as_object_mut().unwrap().remove(OUTPUT);
        },
    ];
    for fault in faults {
        for preview in [true, false] {
            let failure = settle(&mut db, 0, None, preview, fault);
            assert!(matches!(
                failure,
                Err(Error::Invalid("invalid required precision projection"))
            ));
            assert_eq!(db.request(json!({"op":"info"}))?, before);
            assert_eq!(db.begin(intent(0)?)?.inputs()["replayed"], false);
        }
    }
    settle(&mut db, 0, None, false, |data| cue(data, 0))?;
    assert_eq!(result(&mut db)?, true);
    Ok(())
}

#[test]
fn muffled_or_other_listeners_topic_is_not_a_signal() -> Result<()> {
    let mut db = mounted()?;
    settle(&mut db, 0, None, false, |data| {
        let audience = &mut data["journal"]["deliveries"][0]["audience"];
        audience[SUBJECT]["precision"] = "muffled".into();
        audience[SUBJECT]["words"] = Value::Null;
        audience["other"]["words"] = json!("房租");
        audience["other"]["context_cues"] = json!({"topic/1":["房租"]});
    })?;
    assert_eq!(result(&mut db)?, false);
    Ok(())
}

#[test]
fn decay_before_receipt_is_visible_to_the_rule() -> Result<()> {
    for (day, expected) in [(247, true), (248, false), (568, false)] {
        let mut db = mounted()?;
        settle(&mut db, day * 1440, None, false, |data| cue(data, 0))?;
        assert_eq!(result(&mut db)?, expected);
    }
    Ok(())
}

#[test]
fn preview_retry_and_revocation_check_the_mounted_slot() -> Result<()> {
    let mut db = mounted()?;
    let trial = settle(&mut db, 0, None, true, |data| cue(data, 0))?;
    assert!(result(&mut db).is_err());
    assert_eq!(db.begin(intent(0)?)?.inputs()["replayed"], false);
    db.activity_grant = false;
    let denied = settle(&mut db, 0, None, false, |data| cue(data, 0));
    assert!(matches!(
        denied,
        Err(Error::Invalid("precision projection revoked"))
    ));
    assert_eq!(db.request(json!({"op":"info"}))?["next"], 1);
    db.activity_grant = true;
    let done = settle(&mut db, 0, None, false, |data| cue(data, 0))?;
    assert_eq!(trial["result"], done["result"]);
    assert_eq!(result(&mut db)?, true);
    db.activity_grant = false;
    assert!(matches!(
        db.begin(intent(0)?),
        Err(Error::Invalid("precision projection revoked"))
    ));
    db.activity_grant = true;
    assert_eq!(db.begin(intent(0)?)?.inputs()["result"], done["result"]);
    assert_eq!(db.request(json!({"op":"info"}))?["next"], 2);
    Ok(())
}

fn expand(data: &mut Value, count: usize) {
    let delivery = data["journal"]["deliveries"][0].clone();
    let outcome = data["state"]["turn"]["outcomes"][0].clone();
    let mut actions = Vec::new();
    let mut deliveries = Vec::new();
    for i in 0..count {
        let mut action = outcome.clone();
        let mut sample = delivery.clone();
        action["id"] = format!("line{i}").into();
        sample["source"]["action"] = action["id"].clone();
        actions.push(action);
        deliveries.push(sample);
    }
    data["state"]["turn"]["outcomes"] = actions.into();
    data["journal"]["deliveries"] = deliveries.into();
}

#[test]
fn excess_never_truncates_and_repeated_delivery_is_not_a_new_action() -> Result<()> {
    let mut db = mounted()?;
    let failure = settle(&mut db, 0, None, false, |data| expand(data, LIMIT + 1));
    assert!(matches!(
        failure,
        Err(Error::Invalid("invalid required precision projection"))
    ));
    assert_eq!(db.request(json!({"op":"info"}))?["next"], 1);
    settle(&mut db, 0, None, false, |data| {
        expand(data, LIMIT);
        cue(data, 0);
        let deliveries = data["journal"]["deliveries"].as_array_mut().unwrap();
        deliveries.push(deliveries[0].clone());
    })?;
    assert_eq!(result(&mut db)?, true);
    let next = db.request(json!({"op":"read","node":1,"section":"private",
        "path":[format!("{ROOT}/observations/next")]}))?;
    assert_eq!(next, 128 + LIMIT);
    Ok(())
}
