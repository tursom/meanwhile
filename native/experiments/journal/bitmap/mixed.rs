//! D21: explicit pending markers distinguish untouched generations from missing data.
use super::*;
use crate::settlement::MANIFEST;

pub(super) fn pending(root: &str, next: u64) -> Value {
    json!({"scope":root,"rule":"local_observation","version":1,"width":WIDTH,"pending_at":next})
}

fn enrollments(before: &Value, after: &Value, manifest: &Value) -> Result<Vec<String>> {
    let initial = matches!(manifest.as_str(), Some(layers::FORMAT | matters::FORMAT));
    if !initial && before["generations"] == after["generations"] {
        return Ok(Vec::new());
    }
    let mut roots = Vec::new();
    for who in object(&after["characters"])?.keys() {
        let id = format!("character:{who}");
        if initial || before["generations"][&id] != after["generations"][&id] {
            roots.push(actor(after, who)?);
        }
    }
    Ok(roots)
}

impl Trial {
    pub(in crate::journal) fn enrollment_keys(
        &self,
        before: &Value,
        after: &Value,
        manifest: &Value,
        receiving: &BTreeSet<String>,
    ) -> Result<Vec<String>> {
        let mut keys = Vec::new();
        for root in enrollments(before, after, manifest)? {
            if !receiving.contains(&root) {
                keys.push(self.coverage(&root));
                keys.push(format!("{root}observations/next"));
            }
        }
        self.stats.lock().unwrap().enrollment_reads = keys.clone();
        Ok(keys)
    }

    pub(in crate::journal) fn enroll(
        &self,
        before: &Value,
        after: &Value,
        rows: &mut Map<String, Value>,
    ) -> Result<()> {
        if !self.single || self.migrate_tail == self.relative {
            return Err(INVALID);
        }
        let target = match (self.relative, rows[MANIFEST].as_str()) {
            (false, Some(layers::FORMAT | BITMAP_LAYERS)) => BITMAP_LAYERS,
            (false, Some(matters::FORMAT | BITMAP_MATTERS)) => BITMAP_MATTERS,
            (true, Some(layers::FORMAT | RELATIVE_LAYERS)) => RELATIVE_LAYERS,
            (true, Some(matters::FORMAT | RELATIVE_MATTERS)) => RELATIVE_MATTERS,
            _ => return Err(INVALID),
        };
        for root in enrollments(before, after, &rows[MANIFEST])? {
            let next = rows
                .get(&format!("{root}observations/next"))
                .map(number)
                .transpose()?
                .unwrap_or(0);
            if rows
                .insert(self.coverage(&root), pending(&root, next))
                .is_some()
            {
                return Err(INVALID);
            }
        }
        rows.insert(MANIFEST.into(), target.into());
        Ok(())
    }

    // True only for revalidation of a pending receiver's old long receipt.
    pub(super) fn awaiting(
        &mut self,
        rows: &Map<String, Value>,
        root: &str,
        seq: u64,
        prior: Option<u64>,
        long: Option<u64>,
    ) -> Result<bool> {
        if self.activations.contains_key(root) {
            return Ok(false);
        }
        let marker = rows.get(&self.coverage(root)).ok_or(INVALID)?;
        if marker.get("pending_at").is_none() {
            return Ok(false);
        }
        let next = rows
            .get(&format!("{root}observations/next"))
            .map(number)
            .transpose()?
            .unwrap_or(0);
        let first = if self.relative {
            relative::page(root, next, 0)
        } else {
            key(root, seq)
        };
        if *marker != pending(root, next) || rows.contains_key(&first) || long != prior {
            return Err(INVALID);
        }
        if prior.is_some() {
            return Ok(true);
        }
        self.activations.insert(root.to_owned(), next);
        Ok(false)
    }
}

const OTHER: &str = "@scope/actors/other/1/";

fn mixed() -> Trial {
    Trial {
        single: true,
        mixed: true,
        migrate_tail: true,
        ..Trial::default()
    }
}

pub(super) fn world(mut db: Engine, format: &str) -> Result<Engine> {
    let mut private = json!({"$serial":0});
    private[MANIFEST] = format.into();
    private[layers::POLICY] = layers::witness::policy();
    db.request(json!({"op":"start","save_id":"mixed","private":private,"state":{
        "step":0,"story_id":"test","world_id":"test","schema_version":1,"world":{"elapsed_minutes":0},
        "tracking":{"turn":0},"graph":{"events":{}},"pending":[],"rewrites":{"projections":{}},
        "characters":{"listener":{},"other":{}},"items":{"book":{"name":"book"}},
        "generations":{"character:listener":1,"character:other":1,"item:book":1}
    }}))?;
    Ok(db)
}

fn audience(out: &mut Outcome, people: &[&str]) {
    for delivery in &mut out.journal.as_mut().unwrap().deliveries {
        let sample = delivery.audience["listener"].clone();
        delivery.audience.clear();
        for &who in people {
            let mut row = sample.clone();
            row["generation"] = out.state["generations"][format!("character:{who}")].clone();
            delivery.audience.insert(who.to_owned(), row);
        }
    }
}

pub(super) fn send(
    db: &mut Engine,
    people: &[&str],
    count: u64,
    local: bool,
    trial: Option<Trial>,
) -> Result<u64> {
    let (candidate, mut out) = prepare(db, count, local, trial)?;
    audience(&mut out, people);
    number(&db.settle(candidate, out, false)?["result"]["node"])
}

pub(super) fn without_layout(mut rows: Value) -> Value {
    rows.as_object_mut().unwrap().retain(|k, _| {
        k != MANIFEST && !k.contains("/bitmap/") && !k.contains("/contributions/1/")
    });
    rows
}

#[test]
fn lazy_activation_matches_both_original_formats_and_full_reads() -> Result<()> {
    for (source, target) in [
        (layers::FORMAT, BITMAP_LAYERS),
        (matters::FORMAT, BITMAP_MATTERS),
    ] {
        let mut local = world(Engine::memory(), source)?;
        let mut full = world(Engine::memory(), source)?;
        let mut control = world(Engine::memory(), source)?;
        for db in [&mut local, &mut full, &mut control] {
            send(db, &["other"], 2, true, None)?;
            send(db, &["listener"], 1, true, None)?;
        }
        let steps: &[&[&str]] = &[
            &["listener"],
            &["listener"],
            &["other"],
            &["listener", "other"],
        ];
        for (i, people) in steps.iter().enumerate() {
            let trial = mixed();
            let node = send(&mut local, people, 1, true, Some(trial.clone()))?;
            assert_eq!(send(&mut full, people, 1, false, Some(mixed()))?, node);
            assert_eq!(send(&mut control, people, 1, true, None)?, node);
            let stats = trial.stats.lock().unwrap();
            assert!(!stats.full);
            assert_eq!(stats.legacy_reads, [1, 0, 2, 0][i]);
            assert_eq!(stats.requested.len(), people.len());
            if i == 0 {
                assert_eq!(
                    stats.enrollment_reads,
                    vec![boundary::key(OTHER), format!("{OTHER}observations/next")]
                );
            } else {
                assert!(stats.enrollment_reads.is_empty());
            }
            let rows = snapshot(&mut local, node)?;
            assert_eq!(rows, snapshot(&mut full, node)?);
            assert_eq!(rows[MANIFEST], target);
            assert_eq!(rows[boundary::key(ROOT)], boundary::marker(ROOT, 1));
            if i < 2 {
                assert_eq!(rows[boundary::key(OTHER)], pending(OTHER, 2));
                assert!(rows.get(key(OTHER, 0)).is_none());
            } else {
                assert_eq!(rows[boundary::key(OTHER)], boundary::marker(OTHER, 2));
            }
            assert!(rows.get(legacy_at(OTHER, 2)?).is_none());
            assert!(rows.get(legacy_key(1)?).is_none());
            assert_eq!(
                without_layout(rows),
                without_layout(snapshot(&mut control, node)?)
            );
        }
    }
    Ok(())
}

#[test]
fn old_event_replay_does_not_activate_a_pending_receiver() -> Result<()> {
    let mut db = world(Engine::memory(), layers::FORMAT)?;
    let old = linked_event(&mut db, None)?;
    let (candidate, mut out) = boundary::on_branch(&mut db, "main", 1, Some(mixed()))?;
    audience(&mut out, &["other"]);
    db.settle(candidate, out, false)?;
    let before = snapshot(&mut db, 2)?;
    assert_eq!(before[boundary::key(ROOT)], pending(ROOT, 1));
    for conflict in [true, false] {
        let (candidate, mut out) = boundary::on_branch(&mut db, "main", 0, Some(mixed()))?;
        let mut delivery = old.clone();
        if conflict {
            delivery.audience["listener"]["words"] = "changed".into();
        }
        out.journal.as_mut().unwrap().deliveries.push(delivery);
        let result = db.settle(candidate, out, false);
        if conflict {
            assert!(matches!(
                result,
                Err(Error::Invalid("conflicting contribution replay"))
            ));
        } else {
            result?;
            assert_eq!(snapshot(&mut db, 3)?, before);
        }
    }
    Ok(())
}

#[test]
fn missing_or_swapped_markers_never_authorize_conversion() -> Result<()> {
    let mut db = world(Engine::memory(), layers::FORMAT)?;
    send(&mut db, &["other"], 1, true, None)?;
    let node = send(&mut db, &["listener"], 1, true, Some(mixed()))?;
    let snapshot = snapshot(&mut db, node)?;
    for (root, peer) in [(ROOT, OTHER), (OTHER, ROOT)] {
        for wrong in [
            None,
            Some(snapshot[boundary::key(peer)].clone()),
            Some(pending(root, 99)),
        ] {
            let mut broken = snapshot.as_object().unwrap().clone();
            broken.remove(&boundary::key(root));
            if let Some(marker) = wrong {
                broken.insert(boundary::key(root), marker);
            }
            assert!(mixed()
                .check(&broken, root, 1, None, &legacy_at(root, 1)?)
                .is_err());
        }
    }
    for trial in [
        None,
        Some(Trial::default()),
        Some(Trial {
            single: true,
            ..Trial::default()
        }),
    ] {
        assert!(matches!(
            send(&mut db, &["other"], 1, true, trial),
            Err(Error::Invalid("world identity changed"))
        ));
    }
    assert_eq!(db.request(json!({"op":"info"}))?["next"], node + 1);
    Ok(())
}

pub(super) fn matter(
    db: &mut Engine,
    trial: Option<Trial>,
    revision: u64,
    change: Value,
) -> Result<u64> {
    let mut intent = request(db, 1)?;
    intent.kind = "play.matters".into();
    intent.payload["draft"] = json!({"minutes":0});
    intent.payload["evidence"] = json!([{"action":"line0","subject":"listener","key":"loan","revision":revision,"change":change}]);
    let (candidate, mut out) = prepare_on(db, intent, false, trial)?;
    let act = &mut out.state["turn"]["outcomes"][0];
    act["roles"] = json!({"actor":"character:other","addressee":"character:listener"});
    act["generations"] = json!({"actor":1,"addressee":1});
    act["params"] = json!({"words":"book"});
    let journal = out.journal.as_mut().unwrap();
    let sample = &mut journal.deliveries[0].audience["listener"];
    sample["words"] = "book".into();
    sample["visual_mark"] = "peer".into();
    journal.matter_witnesses = json!({"line0":{"book":{"name":"book","generation":1,"at":0}}});
    number(&db.settle(candidate, out, false)?["result"]["node"])
}

#[test]
fn matters_survive_cutover_and_invalid_evidence_rolls_it_back() -> Result<()> {
    let book = format!("{ROOT}matters/1");
    let mut db = world(Engine::memory(), matters::FORMAT)?;
    let mut control = world(Engine::memory(), matters::FORMAT)?;
    for store in [&mut db, &mut control] {
        matter(store, None, 0, json!({"op":"confirm","item":"book"}))?;
    }
    let before = db.request(json!({"op":"info"}))?;
    assert!(matches!(
        matter(&mut db, Some(mixed()), 9, json!({"op":"dispute"})),
        Err(Error::Invalid("invalid matter evidence"))
    ));
    assert_eq!(db.request(json!({"op":"info"}))?, before);
    assert_eq!(snapshot(&mut db, 1)?[MANIFEST], matters::FORMAT);
    for (revision, op, status) in [(1, "dispute", "disputed"), (2, "cancel", "cancelled")] {
        let node = matter(&mut db, Some(mixed()), revision, json!({"op":op}))?;
        assert_eq!(
            matter(&mut control, None, revision, json!({"op":op}))?,
            node
        );
        let rows = snapshot(&mut db, node)?;
        assert_eq!(rows[MANIFEST], BITMAP_MATTERS);
        assert_eq!(rows[&book]["loan"]["status"], status);
        assert_eq!(rows[&book]["loan"]["revision"], revision + 1);
        assert_eq!(rows[boundary::key(OTHER)], pending(OTHER, 0));
        assert_eq!(
            without_layout(rows),
            without_layout(snapshot(&mut control, node)?)
        );
    }
    let mut layered = world(Engine::memory(), layers::FORMAT)?;
    send(&mut layered, &["listener"], 1, true, Some(mixed()))?;
    assert!(matches!(
        matter(
            &mut layered,
            Some(mixed()),
            0,
            json!({"op":"confirm","item":"book"})
        ),
        Err(Error::Invalid("unknown story operation"))
    ));
    Ok(())
}

#[test]
fn two_recipients_cross_a_page_and_detail_limit_independently() -> Result<()> {
    let mut db = world(Engine::memory(), layers::FORMAT)?;
    let mut control = world(Engine::memory(), layers::FORMAT)?;
    for store in [&mut db, &mut control] {
        for size in [32, 32, 32, 32, 32, 32, 32, 31] {
            send(store, &["other"], size, true, None)?;
        }
    }
    send(&mut db, &["listener"], 1, true, Some(mixed()))?;
    send(&mut control, &["listener"], 1, true, None)?;
    let trial = mixed();
    let node = send(
        &mut db,
        &["other", "listener"],
        2,
        true,
        Some(trial.clone()),
    )?;
    send(&mut control, &["other", "listener"], 2, true, None)?;
    let stats = trial.stats.lock().unwrap();
    assert_eq!(stats.legacy_reads, 255);
    assert_eq!(
        stats.requested,
        vec![key(ROOT, 0), key(OTHER, 0), key(OTHER, 256)]
    );
    assert_eq!(stats.writes, stats.requested);
    assert!(!stats.full);
    let rows = snapshot(&mut db, node)?;
    assert_eq!(rows[key(OTHER, 0)], "f".repeat(64));
    assert_eq!(rows[key(OTHER, 256)], format!("{:064x}", 1));
    assert_eq!(rows[key(ROOT, 0)], format!("{:064x}", 7));
    for (root, expected) in [(ROOT, 3), (OTHER, 128)] {
        let active = rows[format!("{root}retained/1")]["active"]
            .as_object()
            .unwrap();
        assert_eq!(
            active.values().filter(|v| v["detail"] == true).count(),
            expected
        );
    }
    assert_eq!(
        without_layout(rows),
        without_layout(snapshot(&mut control, node)?)
    );
    Ok(())
}

#[test]
fn generation_change_enrolls_only_the_new_receiver() -> Result<()> {
    let mut db = world(Engine::memory(), layers::FORMAT)?;
    let first = send(&mut db, &["other"], 1, true, Some(mixed()))?;
    let before = snapshot(&mut db, first)?;
    let trial = mixed();
    let (candidate, mut out) = prepare(&mut db, 1, true, Some(trial.clone()))?;
    out.state["generations"]["character:other"] = 2.into();
    db.settle(candidate, out, false)?;
    let new = "@scope/actors/other/2/";
    assert_eq!(
        trial.stats.lock().unwrap().enrollment_reads,
        vec![boundary::key(new), format!("{new}observations/next")]
    );
    assert_eq!(snapshot(&mut db, 2)?[boundary::key(new)], pending(new, 0));
    let node = send(&mut db, &["other"], 1, true, Some(mixed()))?;
    let rows = snapshot(&mut db, node)?;
    assert_eq!(rows[boundary::key(new)], boundary::marker(new, 0));
    assert_eq!(rows[key(new, 0)], format!("{:064x}", 1));
    for (k, v) in before
        .as_object()
        .unwrap()
        .iter()
        .filter(|(k, _)| k.starts_with(OTHER))
    {
        assert_eq!(&rows[k], v);
    }
    Ok(())
}

#[cfg(feature = "sqlite")]
#[test]
fn fork_undo_and_reopen_keep_pending_status_local() -> Result<()> {
    let dir = tempfile::tempdir()?;
    let path = dir.path().join("mixed.sqlite");
    let mut db = world(Engine::sqlite(&path, true)?, matters::FORMAT)?;
    send(&mut db, &["other"], 1, true, None)?;
    let parent = send(&mut db, &["listener"], 1, true, Some(mixed()))?;
    db.request(json!({"op":"fork","name":"later","node":parent}))?;
    let active = send(&mut db, &["other"], 1, true, Some(mixed()))?;
    drop(db);
    let mut db = Engine::sqlite(path, false)?;
    let info = db.request(json!({"op":"info"}))?;
    assert_eq!(info["branches"]["later"]["head"], parent);
    assert_eq!(
        snapshot(&mut db, parent)?[boundary::key(OTHER)],
        pending(OTHER, 1)
    );
    assert_eq!(
        snapshot(&mut db, active)?[boundary::key(OTHER)],
        boundary::marker(OTHER, 1)
    );
    db.request(json!({"op":"undo","branch":"main","expected":info["branches"]["main"]}))?;
    let (candidate, mut out) = boundary::on_branch(&mut db, "later", 2, Some(mixed()))?;
    audience(&mut out, &["other"]);
    let later = number(&db.settle(candidate, out, false)?["result"]["node"])?;
    assert_eq!(
        snapshot(&mut db, later)?[key(OTHER, 0)],
        format!("{:064x}", 7)
    );
    let node = send(&mut db, &["listener"], 1, true, Some(mixed()))?;
    let rows = snapshot(&mut db, node)?;
    assert_eq!(rows[boundary::key(OTHER)], pending(OTHER, 1));
    assert!(rows.get(key(OTHER, 0)).is_none());
    Ok(())
}
