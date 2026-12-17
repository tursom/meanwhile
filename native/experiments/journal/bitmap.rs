//! D18-D23: test-only observation receipt layouts. No wire opt-in.
use super::*;
use std::sync::{Arc, Mutex};

pub(super) mod boundary;
mod crowd;
mod mixed;
mod relative;
mod single;
mod tail;
mod trust;

const WIDTH: u64 = 256;
const INVALID: Error = Error::Invalid("inconsistent shadow receipt page");

fn key(root: &str, seq: u64) -> String {
    format!("{root}bitmap/1/local_observation/1/256/{:020}", seq / WIDTH)
}

#[derive(Default, Debug)]
struct Stats {
    header_keys: usize,
    tail_keys: usize,
    requested: Vec<String>,
    legacy_reads: usize,
    enrollment_reads: Vec<String>,
    writes: Vec<String>,
    full: bool,
    denied: bool,
}

#[derive(Default, Clone)]
pub(super) struct Trial {
    stats: Arc<Mutex<Stats>>,
    changes: BTreeMap<String, [u8; 32]>,
    activations: BTreeMap<String, u64>,
    migrate_tail: bool,
    pub(super) single: bool,
    pub(super) mixed: bool,
    pub(super) relative: bool,
    pub(super) incremental: bool,
    legacy_limit: Option<usize>,
    verified: usize,
}

fn legacy_key(seq: u64) -> Result<String> {
    legacy_at(ROOT, seq)
}

fn legacy_at(root: &str, seq: u64) -> Result<String> {
    let (who, generation) = root
        .strip_prefix("@scope/actors/")
        .and_then(|s| s.strip_suffix('/'))
        .and_then(|s| s.split_once('/'))
        .ok_or(INVALID)?;
    let generation: u64 = generation.parse().map_err(|_| INVALID)?;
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
    Ok(format!("{root}contributions/1/{}", identity.key()?))
}

impl Trial {
    pub(super) fn full_read(&self) {
        self.stats.lock().unwrap().full = true;
    }

    pub(super) fn plan(
        &self,
        roots: &BTreeSet<String>,
        rows: &Value,
        probe: &Value,
        tail: &mut Vec<String>,
    ) -> Result<()> {
        let mut pages = Vec::new();
        let mut backfill = Vec::new();
        let mut total = 0;
        for root in roots {
            let counter = format!("{root}observations/next");
            let start = rows.get(&counter).map(number).transpose()?.unwrap_or(0);
            let end = number(&probe[&counter])?;
            if start < end {
                let marker = rows.get(self.coverage(root));
                if self.relative {
                    let origin = match marker {
                        Some(raw) if *raw != mixed::pending(root, start) => {
                            relative::origin(root, raw, start)?
                        }
                        _ => start,
                    };
                    let first = (start - origin) / WIDTH;
                    let last = (end - 1 - origin) / WIDTH;
                    pages.extend((first..=last).map(|index| relative::page(root, origin, index)));
                    continue;
                }
                if self.migrate_tail
                    && (marker.is_none()
                        || (self.mixed && marker == Some(&mixed::pending(root, start))))
                {
                    if !self.mixed && root != ROOT {
                        return Err(INVALID);
                    }
                    total = self.charge(total, start)?;
                    backfill.push((root, start - start % WIDTH..start));
                }
                pages.extend((start / WIDTH..=(end - 1) / WIDTH).map(|p| key(root, p * WIDTH)));
            }
        }
        // Reject the entire plan before allocating or looking up any old keys.
        for (root, seqs) in backfill {
            for seq in seqs {
                tail.push(legacy_at(root, seq)?);
            }
        }
        let mut stats = self.stats.lock().unwrap();
        stats.legacy_reads = total;
        stats.requested.extend(pages.iter().cloned());
        tail.extend(pages);
        Ok(())
    }

    pub(super) fn check(
        &mut self,
        rows: &Map<String, Value>,
        root: &str,
        seq: u64,
        prior: Option<u64>,
        legacy: &str,
    ) -> Result<()> {
        let long = rows.get(legacy).map(number).transpose()?;
        if self.mixed {
            if self.awaiting(rows, root, seq, prior, long)? {
                return Ok(());
            }
        } else if self.single
            && (root != ROOT
                || (rows
                    .get(crate::settlement::MANIFEST)
                    .and_then(Value::as_str)
                    == Some(BITMAP_FORMAT)
                    && !rows.contains_key(&boundary::key(root))))
        {
            return Err(INVALID);
        }
        if self.relative {
            let origin = if let Some(&start) = self.activations.get(root) {
                start
            } else {
                let raw = rows.get(&self.coverage(root)).ok_or(INVALID)?;
                let next = number(
                    rows.get(&format!("{root}observations/next"))
                        .ok_or(INVALID)?,
                )?;
                relative::origin(root, raw, next)?
            };
            let Some(index) = seq.checked_sub(origin) else {
                return if prior == Some(seq) && long == prior {
                    Ok(())
                } else {
                    Err(INVALID)
                };
            };
            if long.is_some() {
                return Err(INVALID);
            }
            let path = relative::page(root, origin, index / WIDTH);
            return self.check_page(rows, root, index, prior, path);
        }
        let path = key(root, seq);
        let legacy_only = self.legacy_only(rows, root, seq, prior.is_some())?;
        let expected_long = if self.single {
            let start = self
                .activations
                .get(root)
                .copied()
                .or_else(|| rows.get(&boundary::key(root))?["activated_at"].as_u64())
                .ok_or(INVALID)?;
            prior.filter(|n| *n < start)
        } else {
            prior
        };
        if long != expected_long {
            return Err(INVALID);
        }
        if legacy_only {
            if rows.contains_key(&path) || self.changes.contains_key(&path) {
                return Err(INVALID);
            }
            return Ok(());
        }
        self.check_page(rows, root, seq, prior, path)
    }

    fn check_page(
        &mut self,
        rows: &Map<String, Value>,
        root: &str,
        seq: u64,
        prior: Option<u64>,
        path: String,
    ) -> Result<()> {
        let offset = (seq % WIDTH) as usize;
        let mut page = [0; 32];
        if let Some(staged) = self.changes.get(&path) {
            page = *staged;
        } else if let Some(raw) = rows.get(&path) {
            let text = raw.as_str().ok_or(INVALID)?;
            hex::decode_to_slice(text, &mut page).map_err(|_| INVALID)?;
            if page == [0; 32] || hex::encode(page) != text {
                return Err(INVALID);
            }
        } else if self.activations.get(root) == Some(&seq)
            && self.migrate_tail
            && (self.mixed || root == ROOT)
            && prior.is_none()
        {
            // Only rebuild the partial tail, never assume a set bit from next.
            // Full candidates bypass the local planner, so enforce the same limit here.
            self.verified = self.charge(self.verified, seq)?;
            for i in 0..offset {
                let old = seq - offset as u64 + i as u64;
                if rows.get(&legacy_at(root, old)?).and_then(Value::as_u64) != Some(old) {
                    return Err(INVALID);
                }
                page[31 - i / 8] |= 1 << (i % 8);
            }
        } else if offset != 0 || prior.is_some() {
            return Err(INVALID);
        }
        // Same low-bit-first numbering and big-endian hex as the D17 oracle.
        let byte = &mut page[31 - offset / 8];
        let mask = 1 << (offset % 8);
        if (*byte & mask != 0) != prior.is_some() {
            return Err(INVALID);
        }
        if prior.is_none() {
            *byte |= mask;
            self.changes.insert(path, page);
        }
        Ok(())
    }

    pub(super) fn finish(self, rows: &mut Map<String, Value>) -> Result<()> {
        let mut stats = self.stats.lock().unwrap();
        if stats.denied {
            return Err(Error::Invalid("shadow grant revoked"));
        }
        if self.single && rows[crate::settlement::MANIFEST] == crate::recall::FORMAT {
            if !self.activations.contains_key(ROOT) {
                return Err(INVALID);
            }
            rows.insert(crate::settlement::MANIFEST.into(), BITMAP_FORMAT.into());
        }
        for (root, start) in &self.activations {
            let (page, marker) = if self.relative {
                (
                    relative::page(root, *start, 0),
                    relative::marker(root, *start),
                )
            } else {
                (key(root, *start), boundary::marker(root, *start))
            };
            if !self.changes.contains_key(&page) {
                return Err(INVALID);
            }
            rows.insert(self.coverage(root), marker);
        }
        for (path, bytes) in self.changes {
            stats.writes.push(path.clone());
            rows.insert(path, hex::encode(bytes).into());
        }
        Ok(())
    }
}

use crate::{Candidate, Engine, Intent, Outcome, WorldStore};

const ROOT: &str = "@scope/actors/listener/1/";

fn open(db: Engine) -> Result<Engine> {
    let mut private = json!({"$serial":0});
    private[crate::settlement::MANIFEST] = crate::recall::FORMAT.into();
    initialize(db, private)
}

fn initialize(mut db: Engine, private: Value) -> Result<Engine> {
    db.request(json!({"op":"start", "save_id":"bitmap", "private":private,"state":{
        "step":0,"story_id":"test","world_id":"test","schema_version":1,"world":{"elapsed_minutes":0},
        "tracking":{"turn":0},"graph":{"events":{}},"pending":[],"rewrites":{"projections":{}},
        "characters":{"listener":{}},"generations":{"character:listener":1}
    }}))?;
    Ok(db)
}

fn request(db: &mut Engine, count: u64) -> Result<Intent> {
    let info = db.request(json!({"op":"info"}))?;
    Ok(serde_json::from_value(
        json!({"kind":"play","branch":"main","expected":info["branches"]["main"],
        "request_id":format!("batch{}-{count}",info["next"]),"payload":{"minutes":0,"count":count}}),
    )?)
}

fn prepare(
    db: &mut Engine,
    count: u64,
    local: bool,
    trial: Option<Trial>,
) -> Result<(Candidate, Outcome)> {
    let intent = request(db, count)?;
    prepare_on(db, intent, local, trial)
}

fn prepare_on(
    db: &mut Engine,
    intent: Intent,
    local: bool,
    trial: Option<Trial>,
) -> Result<(Candidate, Outcome)> {
    let count = number(&intent.payload["count"])?;
    let candidate = db.begin_mode(intent, local)?;
    let mut input = candidate.inputs();
    let mut state = input["state"].take();
    let step = number(&state["step"])? + 1;
    state["step"] = step.into();
    state["tracking"]["turn"] = step.into();
    let mut actions = Vec::new();
    let mut deliveries = Vec::new();
    for i in 0..count {
        let id = format!("line{i}");
        actions.push(json!({"type":"speech.LocalSpokenV1","id":id,"at":0}));
        deliveries.push(json!({"source":{"action":id},"audience":{"listener":{
            "minute":0,"generation":state["generations"]["character:listener"],"precision":"clear","words":"heard"}}}));
    }
    state["turn"] = json!({"minutes":0,"outcomes":actions});
    let mut journal: Journal =
        serde_json::from_value(json!({"channel":[100,8],"visual_version":3,
        "events":[],"deliveries":deliveries}))?;
    journal.bitmap = trial;
    Ok((
        candidate,
        Outcome {
            state,
            private: input["private"].take(),
            summary: json!({"step":step,"minutes":0}),
            result: json!({"rendered":"done"}),
            journal: Some(journal),
        },
    ))
}

fn post(db: &mut Engine, count: u64, local: bool, trial: Option<Trial>) -> Result<Value> {
    let (candidate, outcome) = prepare(db, count, local, trial)?;
    db.settle(candidate, outcome, false)
}

fn snapshot(db: &mut Engine, node: u64) -> Result<Value> {
    db.request(json!({"op":"read","node":node,"section":"private"}))
}

#[test]
fn local_and_full_match_long_keys_across_pages() -> Result<()> {
    let mut local = open(Engine::memory())?;
    let mut full = open(Engine::memory())?;
    let mut control = open(Engine::memory())?;
    let mut start = 0;
    for count in [32, 32, 32, 32, 32, 32, 32, 31, 3, 32] {
        let trial = Trial::default();
        let receipt = post(&mut local, count, true, Some(trial.clone()))?;
        assert_eq!(
            receipt,
            post(&mut full, count, false, Some(Trial::default()))?
        );
        assert_eq!(receipt, post(&mut control, count, true, None)?);
        let node = number(&receipt["result"]["node"])?;
        let end = start + count;
        let pages: Vec<_> = (start / WIDTH..=(end - 1) / WIDTH)
            .map(|n| key(ROOT, n * WIDTH))
            .collect();
        let stats = trial.stats.lock().unwrap();
        assert!(!stats.full);
        assert_eq!(stats.requested, pages);
        assert_eq!(stats.writes, pages);
        let mut actual = snapshot(&mut local, node)?;
        assert_eq!(actual, snapshot(&mut full, node)?);
        assert_eq!(
            actual.as_object_mut().unwrap().remove(&boundary::key(ROOT)),
            Some(boundary::marker(ROOT, 0))
        );
        for page in 0..=(end - 1) / WIDTH {
            let bits = (end - page * WIDTH).min(WIDTH) as usize;
            let mut expected = "f".repeat(bits / 4);
            if bits % 4 != 0 {
                expected.insert(0, ['0', '1', '3', '7'][bits % 4]);
            }
            let stored = actual
                .as_object_mut()
                .unwrap()
                .remove(&key(ROOT, page * WIDTH))
                .unwrap();
            assert_eq!(stored, format!("{expected:0>64}"));
        }
        assert_eq!(actual, snapshot(&mut control, node)?);
        start = end;
    }
    Ok(())
}

#[test]
fn explicit_tail_conversion_is_bounded_and_preserves_legacy_history() -> Result<()> {
    let mut db = open(Engine::memory())?;
    for _ in 0..15 {
        post(&mut db, 32, true, None)?;
    }
    post(&mut db, 31, true, None)?;
    let before = snapshot(&mut db, 16)?;
    assert_eq!(before[format!("{ROOT}observations/next")], 511);
    let trial = Trial {
        migrate_tail: true,
        ..Trial::default()
    };
    post(&mut db, 2, true, Some(trial.clone()))?;
    let stats = trial.stats.lock().unwrap();
    assert!(!stats.full);
    assert_eq!(stats.legacy_reads, 255);
    assert_eq!(stats.requested, vec![key(ROOT, 256), key(ROOT, 512)]);
    assert_eq!(stats.writes, stats.requested);
    let rows = snapshot(&mut db, 17)?;
    assert!(rows.get(key(ROOT, 0)).is_none());
    assert_eq!(rows[key(ROOT, 256)], "f".repeat(64));
    assert_eq!(rows[key(ROOT, 512)], format!("{:064x}", 1));
    for i in 0..513 {
        assert_eq!(rows[legacy_key(i)?], i);
    }
    assert_eq!(snapshot(&mut db, 16)?, before);
    let next = Trial::default();
    post(&mut db, 1, true, Some(next.clone()))?;
    assert_eq!(next.stats.lock().unwrap().legacy_reads, 0);
    assert_eq!(
        snapshot(&mut db, 18)?[key(ROOT, 512)],
        format!("{:064x}", 3)
    );
    Ok(())
}

#[test]
fn missing_or_wrong_legacy_receipt_cannot_be_inferred_from_next() -> Result<()> {
    let mut db = open(Engine::memory())?;
    post(&mut db, 3, true, None)?;
    let initial = snapshot(&mut db, 1)?;
    for value in [None, Some(json!(false)), Some(json!(2))] {
        let mut rows = initial.clone();
        rows.as_object_mut().unwrap().remove(&legacy_key(1)?);
        if let Some(v) = value {
            rows[legacy_key(1)?] = v;
        }
        let mut trial = Trial {
            migrate_tail: true,
            ..Trial::default()
        };
        assert!(trial
            .check(rows.as_object().unwrap(), ROOT, 3, None, &legacy_key(3)?)
            .is_err());
        assert!(trial.changes.is_empty());
    }
    Ok(())
}

#[test]
fn same_page_layout_for_both_layered_formats() -> Result<()> {
    for format in [layers::FORMAT, matters::FORMAT] {
        let mut private = json!({"$serial":0});
        private[crate::settlement::MANIFEST] = format.into();
        private[layers::POLICY] = layers::witness::policy();
        let mut db = initialize(Engine::memory(), private)?;
        for _ in 0..2 {
            let trial = Trial::default();
            post(&mut db, 2, true, Some(trial.clone()))?;
            let stats = trial.stats.lock().unwrap();
            assert!(!stats.full);
            assert_eq!(stats.requested, vec![key(ROOT, 0)]);
        }
        let rows = snapshot(&mut db, 2)?;
        assert_eq!(rows[key(ROOT, 0)], format!("{:064x}", 15));
        assert_eq!(
            rows[format!("{ROOT}retained/1")]["active"]
                .as_object()
                .unwrap()
                .len(),
            4
        );
    }
    Ok(())
}

#[test]
fn duplicate_actions_share_a_bit_but_payload_conflicts_abort() -> Result<()> {
    let mut db = open(Engine::memory())?;
    for conflict in [true, false] {
        let trial = Trial::default();
        let (candidate, mut out) = prepare(&mut db, 2, true, Some(trial.clone()))?;
        let deliveries = &mut out.journal.as_mut().unwrap().deliveries;
        let mut duplicate = deliveries[0].clone();
        if conflict {
            duplicate.audience["listener"]["words"] = "other".into();
        }
        deliveries.push(duplicate);
        let result = db.settle(candidate, out, false);
        if conflict {
            assert!(matches!(
                result,
                Err(Error::Invalid("conflicting contribution replay"))
            ));
            assert_eq!(db.request(json!({"op":"info"}))?["next"], 1);
        } else {
            result?;
            let rows = snapshot(&mut db, 1)?;
            assert_eq!(rows[key(ROOT, 0)], format!("{:064x}", 3));
            assert_eq!(rows[format!("{ROOT}observations/next")], 2);
            assert_eq!(trial.stats.lock().unwrap().writes.len(), 1);
        }
    }
    Ok(())
}

fn linked_event(db: &mut Engine, trial: Option<Trial>) -> Result<Delivery> {
    let (candidate, mut out) = prepare(db, 1, true, trial)?;
    let event = json!({"summary":"quote","participants":[],"witnesses":[],"perspectives":{}});
    out.state["graph"]["events"]["q"] = event.clone();
    out.state["turn"]["graph"] = json!({"events":{"q":event},"event_sources":{"q":"line0"}});
    let journal = out.journal.as_mut().unwrap();
    journal.events.push("q".into());
    let mut old = journal.deliveries[0].clone();
    old.source = Source::Event(0);
    db.settle(candidate, out, false)?;
    Ok(old)
}

#[test]
fn an_unconverted_event_cannot_be_distinguished_from_a_missing_page() -> Result<()> {
    let mut db = open(Engine::memory())?;
    let old = linked_event(&mut db, None)?;
    let before = snapshot(&mut db, 1)?;
    for trial in [Some(Trial::default()), None] {
        let checking = trial.is_some();
        let (candidate, mut out) = prepare(&mut db, 0, true, trial)?;
        let journal = out.journal.as_mut().unwrap();
        journal.events.push("q".into());
        journal.deliveries.push(old.clone());
        let result = db.settle(candidate, out, false);
        if checking {
            assert!(matches!(
                result,
                Err(Error::Invalid("inconsistent shadow receipt page"))
            ));
            assert_eq!(db.request(json!({"op":"info"}))?["next"], 2);
        } else {
            result?;
            assert_eq!(snapshot(&mut db, 2)?, before);
        }
    }
    Ok(())
}

#[test]
fn historical_event_rechecks_old_bit_without_writing_it() -> Result<()> {
    let mut db = open(Engine::memory())?;
    let old = linked_event(&mut db, Some(Trial::default()))?;
    let before = snapshot(&mut db, 1)?;
    for conflict in [true, false] {
        let trial = Trial::default();
        let (candidate, mut out) = prepare(&mut db, 0, true, Some(trial.clone()))?;
        let journal = out.journal.as_mut().unwrap();
        journal.events.push("q".into());
        journal.deliveries.push(old.clone());
        if conflict {
            journal.deliveries[0].audience["listener"]["words"] = "rewrite".into();
        }
        let result = db.settle(candidate, out, false);
        if conflict {
            assert!(matches!(
                result,
                Err(Error::Invalid("conflicting contribution replay"))
            ));
            assert_eq!(db.request(json!({"op":"info"}))?["next"], 2);
        } else {
            result?;
            assert_eq!(snapshot(&mut db, 2)?, before);
        }
        let stats = trial.stats.lock().unwrap();
        assert!(stats.full);
        assert!(stats.writes.is_empty());
    }
    Ok(())
}

#[test]
fn preview_denial_and_stale_candidate_do_not_overwrite_the_page() -> Result<()> {
    let mut db = open(Engine::memory())?;
    post(&mut db, 1, true, Some(Trial::default()))?;
    let before = db.request(json!({"op":"info"}))?;
    let (candidate, out) = prepare(&mut db, 2, true, Some(Trial::default()))?;
    let preview = db.settle(candidate, out, true)?;
    assert_eq!(db.request(json!({"op":"info"}))?, before);
    let trial = Trial::default();
    let (candidate, out) = prepare(&mut db, 2, true, Some(trial.clone()))?;
    trial.stats.lock().unwrap().denied = true;
    assert!(matches!(
        db.settle(candidate, out, false),
        Err(Error::Invalid("shadow grant revoked"))
    ));
    assert_eq!(db.request(json!({"op":"info"}))?, before);
    assert_eq!(
        db.request(json!({"op":"find_receipt","request_id":"batch2-2"}))?,
        Value::Null
    );
    let (stale, out) = prepare(&mut db, 1, true, Some(Trial::default()))?;
    let retry = request(&mut db, 2)?;
    let done = post(&mut db, 2, true, Some(Trial::default()))?;
    assert_eq!(done["result"], preview["result"]);
    assert!(matches!(
        db.settle(stale, out, false),
        Err(Error::Conflict("candidate baseline changed"))
    ));
    assert_eq!(db.begin(retry)?.inputs()["replayed"], true);
    assert_eq!(snapshot(&mut db, 2)?[key(ROOT, 0)], format!("{:064x}", 7));
    Ok(())
}

#[test]
fn missing_tail_and_forged_pages_are_not_accepted() -> Result<()> {
    let mut db = open(Engine::memory())?;
    post(&mut db, 1, true, None)?;
    for local in [true, false] {
        assert!(matches!(
            post(&mut db, 1, local, Some(Trial::default())),
            Err(Error::Invalid("inconsistent shadow receipt page"))
        ));
        let (candidate, mut out) = prepare(&mut db, 1, local, Some(Trial::default()))?;
        out.private[key(ROOT, 0)] = format!("{:064x}", 1).into();
        assert!(matches!(
            db.settle(candidate, out, false),
            Err(Error::Invalid(_))
        ));
    }
    assert_eq!(db.request(json!({"op":"info"}))?["next"], 2);
    Ok(())
}

#[cfg(feature = "sqlite")]
#[test]
fn sqlite_rollback_and_reopen_preserve_the_original_tail() -> Result<()> {
    let dir = tempfile::tempdir()?;
    let path = dir.path().join("bitmap.sqlite");
    let mut db = open(Engine::sqlite(&path, true)?)?;
    post(&mut db, 2, true, Some(Trial::default()))?;
    db.transaction("write")?;
    post(&mut db, 3, true, Some(Trial::default()))?;
    assert_eq!(snapshot(&mut db, 2)?[key(ROOT, 0)], format!("{:064x}", 31));
    db.transaction("rollback")?;
    drop(db);
    let mut db = Engine::sqlite(path, false)?;
    assert_eq!(db.request(json!({"op":"info"}))?["next"], 2);
    assert_eq!(snapshot(&mut db, 1)?[key(ROOT, 0)], format!("{:064x}", 3));
    post(&mut db, 1, true, Some(Trial::default()))?;
    assert_eq!(snapshot(&mut db, 2)?[key(ROOT, 0)], format!("{:064x}", 7));
    Ok(())
}
