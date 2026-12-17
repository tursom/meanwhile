//! D25: a process-local check for one listener's observation bounds, not an ACL.
//! No certificate can arrive via a journal, snapshot, or transfer record.
use super::*;
use crate::settlement::MANIFEST;
use sha2::{Digest, Sha256};

const DIRECTORY: &str = "@scope/actors/listener/1/recall/1";
const STREAM: &str = "observations/rows";
const VERSION: &str = "trial.observation-bounds/1";
const INVALID_PROOF: Error = Error::Invalid("unverified observation directory");

#[derive(Debug, PartialEq)]
struct Pin {
    save: String,
    node: u64,
    root: String,
    version: &'static str,
}

fn pin(db: &mut Engine, node: u64) -> Result<Pin> {
    let info = db.request(json!({"op":"info"}))?;
    let record = db.request(json!({"op":"read","node":node,"section":"record"}))?;
    Ok(Pin {
        save: info["save_id"].as_str().ok_or(INVALID_PROOF)?.into(),
        node,
        root: record["root"].as_str().ok_or(INVALID_PROOF)?.into(),
        version: VERSION,
    })
}

#[derive(Debug)]
struct Verified(Pin);

impl Verified {
    // Cold path: compare every page, not just the tail or the query's winners.
    // Keep only the canonical source rows in the rebuild input.
    fn audit(db: &mut Engine, node: u64) -> Result<Option<Self>> {
        let anchor = pin(db, node)?;
        let state = db.request(json!({"op":"read","node":node}))?;
        let rows = snapshot(db, node)?;
        if actor(&state, "listener")? != ROOT
            || !matches!(
                rows[MANIFEST].as_str(),
                Some(layers::FORMAT | RELATIVE_LAYERS)
            )
        {
            return Err(INVALID_PROOF);
        }
        layers::check_policy(&rows)?;
        let end = rows
            .get(format!("{ROOT}observations/next"))
            .map(number)
            .transpose()?
            .unwrap_or(0);
        let prefix = format!("{ROOT}{STREAM}/");
        let mut rebuild = json!({});
        rebuild[MANIFEST] = rows[MANIFEST].clone();
        let mut count = 0u64;
        for (path, row) in object(&rows)?
            .iter()
            .filter(|(path, _)| path.starts_with(&prefix))
        {
            let seq = number(&row["seq"])?;
            if seq >= end || row["subject"] != "listener" || *path != format!("{prefix}{seq:020}") {
                return Err(INVALID_PROOF);
            }
            rebuild[path] = row.clone();
            count += 1;
        }
        if count != end {
            return Err(INVALID_PROOF);
        }
        crate::recall::refresh(&Value::Null, &mut rebuild)?;
        if rows[DIRECTORY][STREAM] != rebuild[DIRECTORY][STREAM] {
            return Ok(None);
        }
        Ok(Some(Self(anchor)))
    }

    fn matches(&self, db: &mut Engine, node: u64) -> Result<bool> {
        Ok(self.0 == pin(db, node)?)
    }

    // Standalone commits only. With an outer transaction, defer issuance until
    // commit; a successful settle alone is not enough (see rollback test).
    fn advance(&self, db: &mut Engine, change: Change, preview: bool) -> Result<Option<Self>> {
        let intent = request(db, 1)?;
        if !self.matches(db, intent.expected.head)? {
            return Err(INVALID_PROOF);
        }
        let t = tail::trial();
        let (candidate, mut out) = prepare_on(
            db,
            intent,
            !matches!(change, Change::Rehearse),
            Some(t.clone()),
        )?;
        let journal = out.journal.as_mut().unwrap();
        match change {
            Change::Append => (),
            Change::Conflict => {
                let mut other = journal.deliveries[0].clone();
                other.audience["listener"]["words"] = "changed".into();
                journal.deliveries.push(other);
            }
            Change::Rehearse => {
                let path = format!("{ROOT}{STREAM}/{:020}", 0);
                out.state["turn"]["graph"]["recall"]["listener"] = "spoken_0".into();
                out.private[&path] = crate::cognition::run(&json!({
                    "op":"strengthen", "record":out.private[&path],
                    "turn":out.state["tracking"]["turn"], "minute":0,
                    "policy":layers::witness::policy()
                }))
                .map_err(Error::Execution)?;
            }
        }
        let receipt = db.settle(candidate, out, preview)?;
        if preview || receipt["replayed"] == true || receipt["published"] != true {
            return Ok(None);
        }
        let node = number(&receipt["result"]["node"])?;
        let rec = db.request(json!({"op":"read","node":node,"section":"record"}))?;
        if rec["parent"] != self.0.node {
            return Err(INVALID_PROOF);
        }
        if matches!(change, Change::Append) {
            let stats = t.stats.lock().unwrap();
            assert!(!stats.full);
            assert_eq!(stats.requested.len(), 1);
        }
        Ok(Some(Self(pin(db, node)?)))
    }
}

#[derive(Clone, Copy)]
enum Change {
    Append,
    Conflict,
    Rehearse,
}

fn source(counts: &[u64]) -> Result<Engine> {
    let mut db = mixed::world(Engine::memory(), layers::FORMAT)?;
    for &count in counts {
        let (candidate, mut out) = prepare(&mut db, count, true, None)?;
        for delivery in &mut out.journal.as_mut().unwrap().deliveries {
            delivery.audience["listener"]["context_cues"] = json!({"topic/1":["房租"]});
        }
        db.settle(candidate, out, false)?;
    }
    Ok(db)
}

// Construct a checksummed transfer from actual immutable snapshots, changing
// only the requested field in the last snapshot. No database edits.
fn transferred(db: &mut Engine, head: u64, edit: impl FnOnce(&mut Value)) -> Result<Engine> {
    let mut stream = Vec::new();
    let mut header = db.request(json!({"op":"info"}))?;
    header.as_object_mut().unwrap().remove("next");
    header.as_object_mut().unwrap().remove("node_count");
    header["format"] = "meanwhile.transfer/1".into();
    serde_json::to_writer(&mut stream, &header)?;
    stream.push(b'\n');
    let mut edit = Some(edit);
    for node in 0..=head {
        let rec = db.request(json!({"op":"read","node":node,"section":"record"}))?;
        let state = db.request(json!({"op":"read","node":node}))?;
        // mixed::world starts without a turn summary; transfer requires step 0.
        let summary = if node == 0 {
            json!({"step":0})
        } else {
            db.request(json!({"op":"read","node":node,"section":"summary"}))?
        };
        let mut private = snapshot(db, node)?;
        if node == head {
            edit.take().unwrap()(&mut private);
        }
        serde_json::to_writer(
            &mut stream,
            &json!({"node":node,"parent":rec["parent"],"step":rec["step"],
            "state":state,"private":private,"summary":summary}),
        )?;
        stream.push(b'\n');
    }
    let footer = json!({"nodes":head+1,"receipts":0,"sha256":hex::encode(Sha256::digest(&stream))});
    serde_json::to_writer(&mut stream, &footer)?;
    stream.push(b'\n');
    let mut dest = Engine::memory();
    dest.import(stream.as_slice())?;
    assert_eq!(dest.request(json!({"op":"check_timeline"}))?, head + 1);
    Ok(dest)
}

#[test]
fn checked_append_and_rehearsal_match_cold_rebuild() -> Result<()> {
    let mut db = source(&[32, 31])?;
    let initial = Verified::audit(&mut db, 2)?.unwrap();
    let before = db.request(json!({"op":"info"}))?;
    assert!(initial.advance(&mut db, Change::Append, true)?.is_none());
    assert!(initial.advance(&mut db, Change::Conflict, false).is_err());
    assert_eq!(db.request(json!({"op":"info"}))?, before);
    let mut current = initial.advance(&mut db, Change::Append, false)?.unwrap();
    assert!(initial.advance(&mut db, Change::Append, false).is_err());
    for change in [Change::Rehearse, Change::Append] {
        assert_eq!(
            current.0,
            Verified::audit(&mut db, current.0.node)?.unwrap().0
        );
        current = current.advance(&mut db, change, false)?.unwrap();
    }
    assert_eq!(current.0, Verified::audit(&mut db, 5)?.unwrap().0);
    current.0.version = "old";
    assert!(!current.matches(&mut db, 5)?);
    Ok(())
}

#[test]
fn fork_and_undo_select_the_checked_content_not_the_branch_name() -> Result<()> {
    let mut db = source(&[3])?;
    let initial = Verified::audit(&mut db, 1)?.unwrap();
    db.request(json!({"op":"fork","name":"side","node":1}))?;
    let first = initial.advance(&mut db, Change::Append, false)?.unwrap();
    let info = db.request(json!({"op":"info"}))?;
    assert!(initial.matches(&mut db, number(&info["branches"]["side"]["head"])?)?);
    db.request(json!({"op":"undo","branch":"main","expected":info["branches"]["main"]}))?;
    assert!(first.advance(&mut db, Change::Append, false).is_err());
    let replacement = initial.advance(&mut db, Change::Rehearse, false)?.unwrap();
    assert!(!first.matches(&mut db, replacement.0.node)?);
    let mut copy = Engine::memory();
    copy.copy_lineage(&mut db, 3, "another".into())?;
    assert!(!replacement.matches(&mut copy, 3)?);
    assert!(Verified::audit(&mut copy, 3)?.is_some());
    Ok(())
}

#[cfg(feature = "sqlite")]
#[test]
fn rolled_back_node_number_can_be_reused_with_a_different_root() -> Result<()> {
    let dir = tempfile::tempdir()?;
    let path = dir.path().join("trust.sqlite");
    let mut db = mixed::world(Engine::sqlite(&path, true)?, layers::FORMAT)?;
    post(&mut db, 2, true, None)?;
    let parent = Verified::audit(&mut db, 1)?.unwrap();
    db.transaction("write")?;
    post(&mut db, 1, true, Some(tail::trial()))?;
    let provisional = pin(&mut db, 2)?;
    db.transaction("rollback")?;
    drop(db);
    let mut db = Engine::sqlite(path, false)?;
    assert!(parent.matches(&mut db, 1)?);
    post(&mut db, 2, true, Some(tail::trial()))?;
    let committed = Verified::audit(&mut db, 2)?.unwrap().0;
    assert_eq!(provisional.save, committed.save);
    assert_eq!(provisional.node, committed.node);
    assert_ne!(provisional.root, committed.root);
    Ok(())
}

fn corrupt(rows: &mut Value, key: &str) {
    let pages = &mut rows[DIRECTORY][STREAM];
    let last = (pages.as_object().unwrap().len() - 1).to_string();
    pages[&last][key] = match key {
        "cues" => json!([]),
        "base" => json!(1),
        "count" => json!(0),
        _ => unreachable!(),
    };
}

#[test]
fn valid_transfer_checksums_do_not_certify_the_directory() -> Result<()> {
    let mut db = source(&[32, 32, 3])?;
    let old = Verified::audit(&mut db, 3)?.unwrap();
    let mut clean = transferred(&mut db, 3, |_| {})?;
    assert!(Verified::audit(&mut clean, 3)?.is_some());
    for fault in ["cues", "base", "count", "earlier", "absent"] {
        let mut other = transferred(&mut db, 3, |rows| match fault {
            "earlier" => rows[DIRECTORY][STREAM]["0"]["cues"] = json!([]),
            "absent" => {
                rows.as_object_mut().unwrap().remove(DIRECTORY);
            }
            _ => corrupt(rows, fault),
        })?;
        let changed = pin(&mut other, 3)?;
        assert_eq!(old.0.save, changed.save);
        assert_ne!(old.0.root, changed.root);
        assert!(Verified::audit(&mut other, 3)?.is_none());
        assert!(old.advance(&mut other, Change::Append, false).is_err());
        assert_eq!(other.request(json!({"op":"info"}))?["next"], 4);
    }
    Ok(())
}

#[test]
fn missing_source_row_is_not_a_cache_miss() -> Result<()> {
    let mut db = source(&[4])?;
    let mut broken = transferred(&mut db, 1, |rows| {
        rows.as_object_mut()
            .unwrap()
            .remove(&format!("{ROOT}{STREAM}/{:020}", 2));
    })?;
    assert!(matches!(
        Verified::audit(&mut broken, 1),
        Err(Error::Invalid("unverified observation directory"))
    ));
    Ok(())
}

#[test]
#[ignore = "opt-in Python ranking and budget fallback on actual transfers"]
fn guarded_queries_do_not_prune_on_imported_stale_bounds() -> Result<()> {
    let mut db = source(&[32, 31, 2, 32, 31, 1, 32])?;
    let mut samples = Vec::new();
    for fault in ["clean", "cues", "base", "count"] {
        let mut copy = transferred(&mut db, 7, |rows| {
            if fault != "clean" {
                corrupt(rows, fault)
            }
        })?;
        let verified = Verified::audit(&mut copy, 7)?.is_some();
        assert_eq!(verified, fault == "clean");
        samples.push(json!({"fault":fault,"checked":verified,
            "state":copy.request(json!({"op":"read","node":7}))?,"rows":snapshot(&mut copy,7)?}));
    }
    tail::query_probe("tests.compiler.precision_trust_query", &samples)
}
