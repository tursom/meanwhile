//! D23: keep pre-activation receipts as long keys, index only the suffix.
use super::*;
use crate::settlement::MANIFEST;

pub(super) fn trial() -> Trial {
    Trial {
        relative: true,
        mixed: true,
        single: true,
        legacy_limit: Some(0),
        ..Trial::default()
    }
}

impl Trial {
    pub(in crate::journal) fn coverage(&self, root: &str) -> String {
        if self.relative {
            format!("{root}bitmap/2/local_observation/1/256/coverage")
        } else {
            boundary::key(root)
        }
    }
}

pub(super) fn page(root: &str, start: u64, index: u64) -> String {
    format!("{root}bitmap/2/local_observation/1/256/{start:020}/{index:020}")
}

pub(super) fn marker(root: &str, start: u64) -> Value {
    json!({"scope":root,"rule":"local_observation","version":1,"width":WIDTH,
           "encoding":"relative/1","activated_at":start})
}

pub(super) fn origin(root: &str, raw: &Value, next: u64) -> Result<u64> {
    let start = raw["activated_at"].as_u64().ok_or(INVALID)?;
    if start >= next || *raw != marker(root, start) {
        return Err(INVALID);
    }
    Ok(start)
}

#[test]
fn local_and_full_cross_relative_page_not_absolute_page() -> Result<()> {
    let mut local = mixed::world(Engine::memory(), layers::FORMAT)?;
    let mut full = mixed::world(Engine::memory(), layers::FORMAT)?;
    let mut control = mixed::world(Engine::memory(), layers::FORMAT)?;
    for db in [&mut local, &mut full, &mut control] {
        post(db, 3, true, None)?;
    }
    let mut count = 0;
    for size in [32, 32, 32, 32, 32, 32, 32, 31, 3] {
        let t = trial();
        let receipt = post(&mut local, size, true, Some(t.clone()))?;
        assert_eq!(receipt, post(&mut full, size, false, Some(trial()))?);
        assert_eq!(receipt, post(&mut control, size, true, None)?);
        let node = number(&receipt["result"]["node"])?;
        let rows = snapshot(&mut local, node)?;
        assert_eq!(rows, snapshot(&mut full, node)?);
        assert_eq!(rows[MANIFEST], RELATIVE_LAYERS);
        assert_eq!(rows[t.coverage(ROOT)], marker(ROOT, 3));
        let stats = t.stats.lock().unwrap();
        assert_eq!(stats.legacy_reads, 0);
        assert!(!stats.full);
        assert_eq!(
            stats.requested,
            (count / WIDTH..=(count + size - 1) / WIDTH)
                .map(|p| page(ROOT, 3, p))
                .collect::<Vec<_>>()
        );
        assert_eq!(stats.requested, stats.writes);
        count += size;
        for seq in 0..3 {
            assert_eq!(rows[legacy_key(seq)?], seq);
        }
        assert_eq!(
            rows.as_object()
                .unwrap()
                .keys()
                .filter(|k| k.contains("/contributions/1/"))
                .count(),
            3
        );
        if count == 255 {
            assert_eq!(rows[page(ROOT, 3, 0)], format!("7{}", "f".repeat(63)));
            assert!(rows.get(page(ROOT, 3, 1)).is_none());
        } else if count == 258 {
            assert_eq!(rows[page(ROOT, 3, 0)], "f".repeat(64));
            assert_eq!(rows[page(ROOT, 3, 1)], format!("{:064x}", 3));
        }
        assert_eq!(
            mixed::without_layout(rows),
            mixed::without_layout(snapshot(&mut control, node)?)
        );
    }
    Ok(())
}

#[test]
fn two_origins_and_incompatible_readers() -> Result<()> {
    const OTHER: &str = "@scope/actors/other/1/";
    let mut db = mixed::world(Engine::memory(), layers::FORMAT)?;
    mixed::send(&mut db, &["other"], 5, true, None)?;
    mixed::send(&mut db, &["listener"], 2, true, None)?;
    mixed::send(&mut db, &["listener"], 1, true, Some(trial()))?;
    let rows = snapshot(&mut db, 3)?;
    assert_eq!(rows[trial().coverage(OTHER)], mixed::pending(OTHER, 5));
    let node = mixed::send(&mut db, &["listener", "other"], 1, true, Some(trial()))?;
    let rows = snapshot(&mut db, node)?;
    assert_eq!(rows[page(ROOT, 2, 0)], format!("{:064x}", 3));
    assert_eq!(rows[page(OTHER, 5, 0)], format!("{:064x}", 1));
    let absolute = Trial {
        relative: false,
        migrate_tail: true,
        ..trial()
    };
    for old in [None, Some(absolute.clone())] {
        assert!(matches!(
            post(&mut db, 1, true, old),
            Err(Error::Invalid("world identity changed"))
        ));
    }
    let mut other = mixed::world(Engine::memory(), layers::FORMAT)?;
    post(&mut other, 1, true, Some(absolute))?;
    assert!(matches!(
        post(&mut other, 1, true, Some(trial())),
        Err(Error::Invalid("world identity changed"))
    ));
    Ok(())
}

#[test]
fn historical_events_on_both_sides_preserve_payload_checks() -> Result<()> {
    let mut db = mixed::world(Engine::memory(), layers::FORMAT)?;
    let old = linked_event(&mut db, None)?;
    let (candidate, mut out) = boundary::on_branch(&mut db, "main", 1, Some(trial()))?;
    let event = json!({"summary":"second","participants":[],"witnesses":[],"perspectives":{}});
    out.state["graph"]["events"]["r"] = event.clone();
    out.state["turn"]["graph"] = json!({"events":{"r":event},"event_sources":{"r":"line0"}});
    let journal = out.journal.as_mut().unwrap();
    journal.events.push("r".into());
    let mut new = journal.deliveries[0].clone();
    new.source = Source::Event(1);
    db.settle(candidate, out, false)?;
    let baseline = snapshot(&mut db, 2)?;
    assert_eq!(baseline[page(ROOT, 1, 0)], format!("{:064x}", 1));
    assert_eq!(baseline[legacy_key(0)?], 0);
    assert!(baseline.get(legacy_key(1)?).is_none());
    for delivery in [old, new] {
        for changed in [true, false] {
            let before = db.request(json!({"op":"info"}))?;
            let (candidate, mut out) = boundary::on_branch(&mut db, "main", 0, Some(trial()))?;
            let mut sample = delivery.clone();
            if changed {
                sample.audience["listener"]["words"] = "changed".into();
            }
            out.journal.as_mut().unwrap().deliveries.push(sample);
            let result = db.settle(candidate, out, false);
            if changed {
                assert!(matches!(
                    result,
                    Err(Error::Invalid("conflicting contribution replay"))
                ));
                assert_eq!(db.request(json!({"op":"info"}))?, before);
            } else {
                assert_eq!(
                    snapshot(&mut db, number(&result?["result"]["node"])?)?,
                    baseline
                );
            }
        }
    }
    Ok(())
}

#[test]
fn broken_proofs_do_not_fall_back_to_absolute_bits() -> Result<()> {
    let mut db = mixed::world(Engine::memory(), layers::FORMAT)?;
    post(&mut db, 1, true, None)?;
    post(&mut db, 2, true, Some(trial()))?;
    let rows = snapshot(&mut db, 2)?;
    let check = |private: &Value, seq: u64| {
        trial().check(
            private.as_object().unwrap(),
            ROOT,
            seq,
            Some(seq),
            &legacy_key(seq)?,
        )
    };
    for seq in 0..3 {
        check(&rows, seq)?;
    }
    let mut missing = rows.clone();
    missing.as_object_mut().unwrap().remove(&legacy_key(0)?);
    assert!(check(&missing, 0).is_err());
    for path in [trial().coverage(ROOT), page(ROOT, 1, 0)] {
        let mut damaged = rows.clone();
        damaged.as_object_mut().unwrap().remove(&path);
        damaged[key(ROOT, 0)] = format!("{:064x}", 7).into();
        assert!(check(&damaged, 1).is_err());
    }
    let mut damaged = rows.clone();
    damaged[page(ROOT, 1, 0)] = format!("{:064x}", 2).into();
    assert!(check(&damaged, 1).is_err());
    damaged[legacy_key(1)?] = 1.into();
    assert!(check(&damaged, 1).is_err());
    for bad in [marker(ROOT, 3), marker(ROOT, 0), boundary::marker(ROOT, 1)] {
        let mut altered = rows.clone();
        altered[trial().coverage(ROOT)] = bad;
        assert!(check(&altered, 1).is_err());
    }
    Ok(())
}

#[cfg(feature = "sqlite")]
#[test]
fn branch_origins_survive_reopen_and_undo() -> Result<()> {
    let dir = tempfile::tempdir()?;
    let path = dir.path().join("relative.sqlite");
    let mut db = mixed::world(Engine::sqlite(&path, true)?, layers::FORMAT)?;
    post(&mut db, 3, true, None)?;
    db.request(json!({"op":"fork","name":"side","node":1}))?;
    post(&mut db, 2, true, Some(trial()))?;
    let (candidate, out) = boundary::on_branch(&mut db, "side", 4, None)?;
    db.settle(candidate, out, false)?;
    let (candidate, out) = boundary::on_branch(&mut db, "side", 1, Some(trial()))?;
    db.settle(candidate, out, false)?;
    drop(db);
    let mut db = Engine::sqlite(path, false)?;
    let info = db.request(json!({"op":"info"}))?;
    let main = snapshot(&mut db, 2)?;
    let side = snapshot(&mut db, 4)?;
    assert_eq!(main[trial().coverage(ROOT)], marker(ROOT, 3));
    assert_eq!(side[trial().coverage(ROOT)], marker(ROOT, 7));
    assert_eq!(main[page(ROOT, 3, 0)], format!("{:064x}", 3));
    assert_eq!(side[page(ROOT, 7, 0)], format!("{:064x}", 1));
    db.request(json!({"op":"undo","branch":"main","expected":info["branches"]["main"]}))?;
    post(&mut db, 1, true, None)?;
    post(&mut db, 1, true, Some(trial()))?;
    let replacement = snapshot(&mut db, 6)?;
    assert_eq!(replacement[trial().coverage(ROOT)], marker(ROOT, 4));
    assert_eq!(replacement[page(ROOT, 4, 0)], format!("{:064x}", 1));
    assert!(replacement.get(page(ROOT, 3, 0)).is_none());
    assert_eq!(snapshot(&mut db, 2)?, main);
    assert_eq!(snapshot(&mut db, 4)?, side);
    Ok(())
}

#[test]
fn matters_and_receipts_roll_back_together() -> Result<()> {
    let mut db = mixed::world(Engine::memory(), matters::FORMAT)?;
    let mut control = mixed::world(Engine::memory(), matters::FORMAT)?;
    for store in [&mut db, &mut control] {
        mixed::matter(store, None, 0, json!({"op":"confirm","item":"book"}))?;
    }
    let before = db.request(json!({"op":"info"}))?;
    assert!(matches!(
        mixed::matter(&mut db, Some(trial()), 9, json!({"op":"dispute"})),
        Err(Error::Invalid("invalid matter evidence"))
    ));
    assert_eq!(db.request(json!({"op":"info"}))?, before);
    for (revision, op) in [(1, "dispute"), (2, "cancel")] {
        let node = mixed::matter(&mut db, Some(trial()), revision, json!({"op":op}))?;
        mixed::matter(&mut control, None, revision, json!({"op":op}))?;
        let rows = snapshot(&mut db, node)?;
        assert_eq!(rows[MANIFEST], RELATIVE_MATTERS);
        assert_eq!(rows[trial().coverage(ROOT)], marker(ROOT, 1));
        assert_eq!(
            mixed::without_layout(rows),
            mixed::without_layout(snapshot(&mut control, node)?)
        );
    }
    Ok(())
}
