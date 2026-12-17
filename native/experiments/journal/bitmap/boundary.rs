//! D19: a node-local cutover for the dual-write fixture. Old pages stay long-only.
use super::*;

pub(in crate::journal) fn key(root: &str) -> String {
    format!("{root}bitmap/1/local_observation/1/256/coverage")
}

pub(super) fn marker(root: &str, start: u64) -> Value {
    json!({"scope":root,"rule":"local_observation","version":1,"width":WIDTH,
           "activated_at":start,"first_page":start/WIDTH})
}

impl Trial {
    pub(super) fn legacy_only(
        &mut self,
        rows: &Map<String, Value>,
        root: &str,
        seq: u64,
        replay: bool,
    ) -> Result<bool> {
        let next = rows
            .get(&format!("{root}observations/next"))
            .map(number)
            .transpose()?
            .unwrap_or(0);
        let start = if let Some(&start) = self.activations.get(root) {
            start
        } else if let Some(raw) = rows.get(&key(root)) {
            let start = raw["activated_at"].as_u64().ok_or(INVALID)?;
            if start >= next || *raw != marker(root, start) {
                return Err(INVALID);
            }
            start
        } else {
            // Only a new stream or a trusted one-shot conversion can activate.
            if (next != 0 && !self.migrate_tail) || rows.contains_key(&super::key(root, seq)) {
                return Err(INVALID);
            }
            self.activations.insert(root.to_owned(), next);
            next
        };
        // A historical delivery may precede the first append in this candidate.
        // It still needs its long receipt. finish requires a real append.
        if replay && self.activations.contains_key(root) && next == start {
            return Ok(true);
        }
        if seq / WIDTH < start / WIDTH {
            if !replay {
                return Err(INVALID);
            }
            return Ok(true);
        }
        Ok(false)
    }
}

fn convert() -> Trial {
    Trial {
        migrate_tail: true,
        ..Trial::default()
    }
}

pub(super) fn on_branch(
    db: &mut Engine,
    branch: &str,
    count: u64,
    trial: Option<Trial>,
) -> Result<(Candidate, Outcome)> {
    let mut intent = request(db, count)?;
    intent.branch = branch.to_owned();
    intent.expected =
        serde_json::from_value(db.request(json!({"op":"info"}))?["branches"][branch].clone())?;
    let (candidate, mut out) = prepare_on(db, intent, true, trial)?;
    out.journal.as_mut().unwrap().events = out.state["graph"]["events"]
        .as_object()
        .unwrap()
        .keys()
        .cloned()
        .collect();
    Ok((candidate, out))
}

fn append(db: &mut Engine, branch: &str, count: u64, trial: Option<Trial>) -> Result<u64> {
    let (candidate, out) = on_branch(db, branch, count, trial)?;
    number(&db.settle(candidate, out, false)?["result"]["node"])
}

fn replay(db: &mut Engine, branch: &str, delivery: &Delivery) -> Result<u64> {
    let trial = Trial::default();
    let (candidate, mut out) = on_branch(db, branch, 0, Some(trial.clone()))?;
    out.journal
        .as_mut()
        .unwrap()
        .deliveries
        .push(delivery.clone());
    let result = db.settle(candidate, out, false)?;
    assert!(trial.stats.lock().unwrap().writes.is_empty());
    number(&result["result"]["node"])
}

#[test]
fn old_event_before_cutover_replays_without_repairing_old_pages() -> Result<()> {
    let mut db = open(Engine::memory())?;
    let mut old = linked_event(&mut db, None)?;
    for _ in 0..8 {
        append(&mut db, "main", 32, None)?;
    }
    let migrated = append(&mut db, "main", 1, Some(convert()))?;
    let rows = snapshot(&mut db, migrated)?;
    assert_eq!(rows[key(ROOT)], marker(ROOT, 257));
    assert!(rows.get(super::key(ROOT, 0)).is_none());
    assert_eq!(rows[super::key(ROOT, 256)], format!("{:064x}", 3));
    let node = replay(&mut db, "main", &old)?;
    assert_eq!(snapshot(&mut db, node)?, rows);
    old.audience["listener"]["words"] = "changed".into();
    assert!(matches!(
        replay(&mut db, "main", &old),
        Err(Error::Invalid("conflicting contribution replay"))
    ));
    assert_eq!(
        db.request(json!({"op":"info"}))?["branches"]["main"]["head"],
        node
    );
    Ok(())
}

#[test]
fn migrated_tail_replay_requires_page_and_bit_even_with_long_receipt() -> Result<()> {
    let mut db = open(Engine::memory())?;
    let old = linked_event(&mut db, None)?;
    let migrated = append(&mut db, "main", 1, Some(convert()))?;
    let rows = snapshot(&mut db, migrated)?;
    assert_eq!(rows[key(ROOT)], marker(ROOT, 1));
    let node = replay(&mut db, "main", &old)?;
    assert_eq!(snapshot(&mut db, node)?, rows);
    let legacy = legacy_key(0)?;
    for bad in [
        None,
        Some(json!(format!("{:064x}", 2))),
        Some(json!("malformed")),
    ] {
        let mut broken = rows.as_object().unwrap().clone();
        let page = super::key(ROOT, 0);
        broken.remove(&page);
        if let Some(value) = bad {
            broken.insert(page, value);
        }
        assert_eq!(broken[&legacy], 0);
        for mut trial in [Trial::default(), convert()] {
            assert!(trial.check(&broken, ROOT, 0, Some(0), &legacy).is_err());
        }
    }
    Ok(())
}

#[cfg(feature = "sqlite")]
#[test]
fn branch_specific_cutovers_survive_reopen_and_undo() -> Result<()> {
    let dir = tempfile::tempdir()?;
    let path = dir.path().join("boundaries.sqlite");
    let mut db = open(Engine::sqlite(&path, true)?)?;
    let old = linked_event(&mut db, None)?;
    db.request(json!({"op":"fork","name":"late","node":1}))?;
    let early = append(&mut db, "main", 1, Some(convert()))?;
    db.request(json!({"op":"fork","name":"inherited","node":early}))?;
    for _ in 0..7 {
        append(&mut db, "late", 32, None)?;
    }
    let last_legacy = append(&mut db, "late", 31, None)?;
    let trial = convert();
    let late = append(&mut db, "late", 1, Some(trial.clone()))?;
    assert_eq!(trial.stats.lock().unwrap().legacy_reads, 0);
    drop(db);
    let mut db = Engine::sqlite(path, false)?;
    for (branch, origin, at) in [
        ("main", early, 1),
        ("inherited", early, 1),
        ("late", late, 256),
    ] {
        let rows = snapshot(&mut db, origin)?;
        assert_eq!(rows[key(ROOT)], marker(ROOT, at));
        let node = replay(&mut db, branch, &old)?;
        assert_eq!(snapshot(&mut db, node)?, rows);
    }
    for _ in 0..2 {
        let pos = db.request(json!({"op":"info"}))?["branches"]["late"].clone();
        db.request(json!({"op":"undo","branch":"late","expected":pos}))?;
    }
    assert_eq!(
        db.request(json!({"op":"info"}))?["branches"]["late"]["head"],
        last_legacy
    );
    assert!(snapshot(&mut db, last_legacy)?.get(key(ROOT)).is_none());
    append(&mut db, "late", 3, None)?;
    let replacement = append(&mut db, "late", 1, Some(convert()))?;
    assert_eq!(
        snapshot(&mut db, replacement)?[key(ROOT)],
        marker(ROOT, 259)
    );
    assert_eq!(snapshot(&mut db, late)?[key(ROOT)], marker(ROOT, 256));
    let inherited = append(&mut db, "inherited", 1, Some(Trial::default()))?;
    assert_eq!(snapshot(&mut db, inherited)?[key(ROOT)], marker(ROOT, 1));
    Ok(())
}

#[test]
fn generation_change_starts_a_separate_stream() -> Result<()> {
    const NEW: &str = "@scope/actors/listener/2/";
    let mut db = open(Engine::memory())?;
    let old = linked_event(&mut db, None)?;
    let first = append(&mut db, "main", 1, Some(convert()))?;
    let (candidate, mut out) = on_branch(&mut db, "main", 1, Some(Trial::default()))?;
    out.state["generations"]["character:listener"] = 2.into();
    out.journal.as_mut().unwrap().deliveries[0].audience["listener"]["generation"] = 2.into();
    let node = number(&db.settle(candidate, out, false)?["result"]["node"])?;
    let rows = snapshot(&mut db, node)?;
    assert_eq!(rows[key(ROOT)], marker(ROOT, 1));
    assert_eq!(rows[key(NEW)], marker(NEW, 0));
    assert_eq!(
        rows[super::key(ROOT, 0)],
        snapshot(&mut db, first)?[super::key(ROOT, 0)]
    );
    assert_eq!(rows[super::key(NEW, 0)], format!("{:064x}", 1));
    assert!(matches!(
        replay(&mut db, "main", &old),
        Err(Error::Invalid("stale observation endpoint"))
    ));
    let mut relabeled = old;
    relabeled.audience["listener"]["generation"] = 2.into();
    assert!(matches!(
        replay(&mut db, "main", &relabeled),
        Err(Error::Invalid("no prior contribution for recipient"))
    ));
    Ok(())
}

#[test]
fn malformed_or_foreign_marker_cannot_change_the_decision() -> Result<()> {
    let mut db = open(Engine::memory())?;
    post(&mut db, 2, true, Some(Trial::default()))?;
    let mut rows = snapshot(&mut db, 1)?.as_object().unwrap().clone();
    let mut invalid = vec![
        Value::Null,
        marker(ROOT, 2),
        marker("@scope/actors/listener/2/", 0),
    ];
    for (field, value) in [
        ("version", json!(2)),
        ("rule", json!("other")),
        ("first_page", json!(1)),
        ("activated_at", json!(false)),
        ("width", json!(64)),
    ] {
        let mut raw = marker(ROOT, 0);
        raw[field] = value;
        invalid.push(raw);
    }
    rows.remove(&key(ROOT));
    let legacy = legacy_key(0)?;
    assert!(Trial::default()
        .check(&rows, ROOT, 0, Some(0), &legacy)
        .is_err());
    for raw in invalid {
        rows.insert(key(ROOT), raw);
        assert!(Trial::default()
            .check(&rows, ROOT, 0, Some(0), &legacy)
            .is_err());
        assert!(convert()
            .check(&rows, ROOT, 2, None, &legacy_key(2)?)
            .is_err());
    }
    let (candidate, mut out) = prepare(&mut db, 1, false, Some(Trial::default()))?;
    out.private[key(ROOT)] = marker(ROOT, 1);
    assert!(matches!(
        db.settle(candidate, out, false),
        Err(Error::Invalid("event journal is engine-owned"))
    ));
    Ok(())
}

#[test]
fn migration_and_first_page_share_the_same_publication() -> Result<()> {
    let mut db = open(Engine::memory())?;
    post(&mut db, 3, true, None)?;
    let before = db.request(json!({"op":"info"}))?;
    let (candidate, out) = prepare(&mut db, 1, true, Some(convert()))?;
    db.settle(candidate, out, true)?;
    let denied = convert();
    let (candidate, out) = prepare(&mut db, 1, true, Some(denied.clone()))?;
    denied.stats.lock().unwrap().denied = true;
    assert!(matches!(
        db.settle(candidate, out, false),
        Err(Error::Invalid("shadow grant revoked"))
    ));
    assert_eq!(db.request(json!({"op":"info"}))?, before);
    let rows = snapshot(&mut db, 1)?;
    assert!(rows.get(key(ROOT)).is_none());
    assert!(rows.get(super::key(ROOT, 0)).is_none());
    let migrated = append(&mut db, "main", 1, Some(convert()))?;
    let retry = convert();
    let next = append(&mut db, "main", 1, Some(retry.clone()))?;
    assert_eq!(retry.stats.lock().unwrap().legacy_reads, 0);
    assert_eq!(snapshot(&mut db, migrated)?[key(ROOT)], marker(ROOT, 3));
    assert_eq!(snapshot(&mut db, next)?[key(ROOT)], marker(ROOT, 3));
    Ok(())
}

#[test]
fn mixed_conversion_is_independent_of_delivery_order() -> Result<()> {
    let mut snapshots = Vec::new();
    for replay_first in [true, false] {
        let mut db = open(Engine::memory())?;
        let old = linked_event(&mut db, None)?;
        let (candidate, mut out) = on_branch(&mut db, "main", 0, Some(convert()))?;
        out.journal.as_mut().unwrap().deliveries.push(old.clone());
        assert!(matches!(
            db.settle(candidate, out, false),
            Err(Error::Invalid("inconsistent shadow receipt page"))
        ));
        let (candidate, mut out) = on_branch(&mut db, "main", 1, Some(convert()))?;
        let deliveries = &mut out.journal.as_mut().unwrap().deliveries;
        deliveries.insert(if replay_first { 0 } else { 1 }, old);
        db.settle(candidate, out, false)?;
        let rows = snapshot(&mut db, 2)?;
        assert_eq!(rows[key(ROOT)], marker(ROOT, 1));
        assert_eq!(rows[super::key(ROOT, 0)], format!("{:064x}", 3));
        snapshots.push(rows);
    }
    assert_eq!(snapshots[0], snapshots[1]);
    Ok(())
}
