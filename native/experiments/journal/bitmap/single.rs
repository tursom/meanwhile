//! D20: a distinct test-only /4 successor, with no long receipt for new observations.
use super::*;
use crate::settlement::MANIFEST;
use boundary::on_branch;

fn single() -> Trial {
    Trial {
        single: true,
        ..Trial::default()
    }
}

fn migrate() -> Trial {
    Trial {
        migrate_tail: true,
        ..single()
    }
}

fn long_count(rows: &Value) -> usize {
    rows.as_object()
        .unwrap()
        .keys()
        .filter(|key| key.starts_with(&format!("{ROOT}contributions/1/")))
        .count()
}

#[test]
fn only_layout_differs_from_an_independent_legacy_story() -> Result<()> {
    let mut legacy = open(Engine::memory())?;
    let mut local = open(Engine::memory())?;
    let mut full = open(Engine::memory())?;
    let mut start = 0;
    for count in [32, 32, 32, 32, 32, 32, 32, 31, 3, 32] {
        let trial = single();
        let expected = post(&mut legacy, count, true, None)?;
        assert_eq!(
            post(&mut local, count, true, Some(trial.clone()))?,
            expected
        );
        assert_eq!(post(&mut full, count, false, Some(single()))?, expected);
        let node = number(&expected["result"]["node"])?;
        let end = start + count;
        let stats = trial.stats.lock().unwrap();
        assert!(!stats.full);
        assert_eq!(stats.legacy_reads, 0);
        assert_eq!(
            stats.requested,
            (start / WIDTH..=(end - 1) / WIDTH)
                .map(|p| key(ROOT, p * WIDTH))
                .collect::<Vec<_>>()
        );
        assert_eq!(stats.writes, stats.requested);
        let mut actual = snapshot(&mut local, node)?;
        assert_eq!(actual, snapshot(&mut full, node)?);
        assert_eq!(actual[MANIFEST], BITMAP_FORMAT);
        assert_eq!(long_count(&actual), 0);
        assert_eq!(actual[boundary::key(ROOT)], boundary::marker(ROOT, 0));
        let mut original = snapshot(&mut legacy, node)?;
        assert_eq!(long_count(&original), end as usize);
        for seq in 0..end {
            assert_eq!(
                original.as_object_mut().unwrap().remove(&legacy_key(seq)?),
                Some(json!(seq))
            );
            let page = hex::decode(actual[key(ROOT, seq)].as_str().unwrap()).unwrap();
            assert_ne!(page[31 - (seq % WIDTH) as usize / 8] & (1 << (seq % 8)), 0);
        }
        actual
            .as_object_mut()
            .unwrap()
            .retain(|k, _| !k.contains("/bitmap/"));
        actual[MANIFEST] = crate::recall::FORMAT.into();
        assert_eq!(actual, original);
        start = end;
    }
    Ok(())
}

fn replay(db: &mut Engine, delivery: &Delivery, changed: bool) -> Result<u64> {
    let (candidate, mut out) = on_branch(db, "main", 0, Some(single()))?;
    let mut item = delivery.clone();
    if changed {
        item.audience["listener"]["words"] = "changed".into();
    }
    out.journal.as_mut().unwrap().deliveries.push(item);
    number(&db.settle(candidate, out, false)?["result"]["node"])
}

#[test]
fn replay_checks_pre_boundary_tail_and_new_receipts() -> Result<()> {
    // q is the first receipt, located in an old whole page, a migrated
    // partial page or a page written by the single-write format respectively.
    for (count, fresh) in [(256, false), (1, false), (0, true)] {
        let mut db = open(Engine::memory())?;
        let old = linked_event(&mut db, fresh.then(single))?;
        let mut node = 1;
        if !fresh {
            let mut remaining = count - 1;
            while remaining > 0 {
                let size = remaining.min(32);
                let (candidate, out) = on_branch(&mut db, "main", size, None)?;
                db.settle(candidate, out, false)?;
                remaining -= size;
            }
            let (candidate, out) = on_branch(&mut db, "main", 1, Some(migrate()))?;
            node = number(&db.settle(candidate, out, false)?["result"]["node"])?;
        }
        let before = snapshot(&mut db, node)?;
        assert_eq!(long_count(&before), count as usize);
        assert_eq!(before[boundary::key(ROOT)], boundary::marker(ROOT, count));
        assert_eq!(before.get(key(ROOT, 0)).is_some(), count < WIDTH);
        let info = db.request(json!({"op":"info"}))?;
        assert!(matches!(
            replay(&mut db, &old, true),
            Err(Error::Invalid("conflicting contribution replay"))
        ));
        assert_eq!(db.request(json!({"op":"info"}))?, info);
        let after = replay(&mut db, &old, false)?;
        assert_eq!(snapshot(&mut db, after)?, before);
    }
    Ok(())
}

#[test]
fn duplicate_in_one_candidate_needs_no_stored_long_key() -> Result<()> {
    let mut db = open(Engine::memory())?;
    for changed in [true, false] {
        let (candidate, mut out) = prepare(&mut db, 1, true, Some(single()))?;
        let deliveries = &mut out.journal.as_mut().unwrap().deliveries;
        let mut duplicate = deliveries[0].clone();
        if changed {
            duplicate.audience["listener"]["words"] = "another".into();
        }
        deliveries.push(duplicate);
        let result = db.settle(candidate, out, false);
        if changed {
            assert!(matches!(
                result,
                Err(Error::Invalid("conflicting contribution replay"))
            ));
            assert_eq!(db.request(json!({"op":"info"}))?["next"], 1);
        } else {
            result?;
            let rows = snapshot(&mut db, 1)?;
            assert_eq!(long_count(&rows), 0);
            assert_eq!(rows[format!("{ROOT}observations/next")], 1);
            assert_eq!(rows[key(ROOT, 0)], format!("{:064x}", 1));
        }
    }
    Ok(())
}

#[cfg(feature = "sqlite")]
#[test]
fn rollout_is_node_local_and_rollback_restores_the_old_reader() -> Result<()> {
    let dir = tempfile::tempdir()?;
    let path = dir.path().join("single.sqlite");
    let mut db = open(Engine::sqlite(&path, true)?)?;
    post(&mut db, 3, true, None)?;
    let baseline = snapshot(&mut db, 1)?;
    let (candidate, out) = prepare(&mut db, 1, true, Some(migrate()))?;
    db.settle(candidate, out, true)?;
    db.transaction("write")?;
    post(&mut db, 1, true, Some(migrate()))?;
    assert_eq!(snapshot(&mut db, 2)?[MANIFEST], BITMAP_FORMAT);
    db.transaction("rollback")?;
    assert_eq!(snapshot(&mut db, 1)?, baseline);
    post(&mut db, 1, true, Some(migrate()))?;
    db.request(json!({"op":"fork","name":"new","node":2}))?;
    drop(db);
    let mut db = Engine::sqlite(path, false)?;
    let info = db.request(json!({"op":"info"}))?;
    for local in [true, false] {
        for trial in [None, Some(Trial::default())] {
            assert!(matches!(
                post(&mut db, 1, local, trial),
                Err(Error::Invalid("world identity changed"))
            ));
        }
    }
    assert_eq!(db.request(json!({"op":"info"}))?, info);
    db.request(json!({"op":"undo","branch":"main","expected":info["branches"]["main"]}))?;
    post(&mut db, 1, true, None)?;
    let (candidate, out) = on_branch(&mut db, "new", 1, Some(single()))?;
    db.settle(candidate, out, false)?;
    let restored = snapshot(&mut db, 3)?;
    let current = snapshot(&mut db, 4)?;
    assert_eq!(restored[MANIFEST], crate::recall::FORMAT);
    assert_eq!(long_count(&restored), 4);
    assert_eq!(current[MANIFEST], BITMAP_FORMAT);
    assert_eq!(long_count(&current), 3);
    assert_eq!(current[key(ROOT, 0)], format!("{:064x}", 31));
    assert_eq!(snapshot(&mut db, 1)?, baseline);
    Ok(())
}

#[test]
fn missing_proof_or_unexpected_long_key_fails_closed() -> Result<()> {
    let mut db = open(Engine::memory())?;
    post(&mut db, 1, true, Some(single()))?;
    let rows = snapshot(&mut db, 1)?;
    let legacy = legacy_key(0)?;
    for bad in [boundary::key(ROOT), key(ROOT, 0)] {
        let mut damaged = rows.as_object().unwrap().clone();
        damaged.remove(&bad);
        assert!(migrate()
            .check(&damaged, ROOT, 0, Some(0), &legacy)
            .is_err());
        damaged.insert(legacy.clone(), json!(0));
        assert!(single().check(&damaged, ROOT, 0, Some(0), &legacy).is_err());
    }
    let mut extra = rows.as_object().unwrap().clone();
    extra.insert(legacy.clone(), json!(0));
    assert!(single().check(&extra, ROOT, 0, Some(0), &legacy).is_err());
    Ok(())
}

#[test]
fn layout_cannot_be_enabled_by_host_edits_or_applied_to_layered_stories() -> Result<()> {
    let mut db = open(Engine::memory())?;
    let (candidate, mut out) = prepare(&mut db, 1, false, None)?;
    out.private[MANIFEST] = BITMAP_FORMAT.into();
    assert!(matches!(
        db.settle(candidate, out, false),
        Err(Error::Invalid("world identity changed"))
    ));
    assert_eq!(db.request(json!({"op":"info"}))?["next"], 1);
    for format in [layers::FORMAT, matters::FORMAT] {
        let mut private = json!({"$serial":0});
        private[MANIFEST] = format.into();
        private[layers::POLICY] = layers::witness::policy();
        let mut layered = initialize(Engine::memory(), private)?;
        assert!(matches!(
            post(&mut layered, 1, true, Some(single())),
            Err(Error::Invalid("world identity changed"))
        ));
        assert_eq!(layered.request(json!({"op":"info"}))?["next"], 1);
    }
    Ok(())
}

#[test]
fn denial_and_losing_migration_cannot_publish_partial_format() -> Result<()> {
    let mut db = open(Engine::memory())?;
    post(&mut db, 3, true, None)?;
    let denied = migrate();
    let (candidate, out) = prepare(&mut db, 1, true, Some(denied.clone()))?;
    denied.stats.lock().unwrap().denied = true;
    assert!(matches!(
        db.settle(candidate, out, false),
        Err(Error::Invalid("shadow grant revoked"))
    ));
    let (stale, out) = prepare(&mut db, 1, true, Some(migrate()))?;
    post(&mut db, 2, true, None)?;
    assert!(matches!(
        db.settle(stale, out, false),
        Err(Error::Conflict("candidate baseline changed"))
    ));
    let unchanged = snapshot(&mut db, 2)?;
    assert_eq!(unchanged[MANIFEST], crate::recall::FORMAT);
    assert!(!unchanged
        .as_object()
        .unwrap()
        .keys()
        .any(|k| k.contains("/bitmap/")));
    assert_eq!(
        db.request(json!({"op":"find_receipt","request_id":"batch2-1"}))?,
        Value::Null
    );
    post(&mut db, 1, true, Some(migrate()))?;
    let rows = snapshot(&mut db, 3)?;
    assert_eq!(rows[boundary::key(ROOT)], boundary::marker(ROOT, 5));
    assert_eq!(long_count(&rows), 5);
    assert_eq!(rows[key(ROOT, 0)], format!("{:064x}", 63));
    Ok(())
}
