//! D24: compare local append against the full private root at every step.
use super::*;

pub(super) fn trial() -> Trial {
    Trial {
        incremental: true,
        ..relative::trial()
    }
}

#[test]
fn local_tail_and_full_refresh_match_every_node() -> Result<()> {
    let mut local = mixed::world(Engine::memory(), layers::FORMAT)?;
    let mut full = mixed::world(Engine::memory(), layers::FORMAT)?;
    let mut next = 0;
    for count in [1, 31, 31, 2, 32, 30, 1, 1] {
        let t = trial();
        let mut node = 0;
        for (db, partial) in [(&mut local, true), (&mut full, false)] {
            let (candidate, mut out) = prepare(
                db,
                count,
                partial,
                Some(if partial { t.clone() } else { trial() }),
            )?;
            let first = &mut out.journal.as_mut().unwrap().deliveries[0].audience["listener"];
            first["context_cues"] = json!({"topic/1":["房租",format!("q{next}")]});
            first["visual_mark"] = format!("v{next}").into();
            node = number(&db.settle(candidate, out, false)?["result"]["node"])?;
        }
        next += count;
        assert!(!t.stats.lock().unwrap().full);
        let rows = snapshot(&mut local, node)?;
        assert_eq!(rows, snapshot(&mut full, node)?);
        let page = (next - 1) / crate::recall::WIDTH;
        assert_eq!(
            rows[format!("{ROOT}recall/1")]["observations/rows"][page.to_string()]["count"],
            next - page * crate::recall::WIDTH
        );
    }
    Ok(())
}

#[test]
fn rehearsal_recomputes_the_whole_page_then_allows_append() -> Result<()> {
    let mut db = mixed::world(Engine::memory(), layers::FORMAT)?;
    post(&mut db, 2, true, Some(trial()))?;
    let path = format!("{ROOT}observations/rows/{:020}", 0);
    let directory = format!("{ROOT}recall/1");
    let (candidate, mut out) = prepare(&mut db, 1, false, Some(trial()))?;
    out.state["turn"]["graph"]["recall"]["listener"] = "spoken_0".into();
    out.private[&path] =
        crate::cognition::run(&json!({"op":"strengthen","record":out.private[&path],
        "turn":2,"minute":0,"policy":layers::witness::policy()}))
        .map_err(Error::Execution)?;
    db.settle(candidate, out, false)?;
    post(&mut db, 1, true, Some(trial()))?;
    let mut rows = snapshot(&mut db, 3)?;
    let page = rows[&directory]["observations/rows"]["0"].clone();
    assert_eq!(page["count"], 4);
    assert_eq!(page["base"], rows[&path]["base"]);
    assert_eq!(page["stability"], rows[&path]["stability"]);
    assert_eq!(page["base"], 100);
    assert_eq!(page["stability"], 12);
    assert_eq!(rows[&path]["strengthened_turn"], 2);
    let saved = rows.as_object_mut().unwrap().remove(&directory).unwrap();
    crate::recall::refresh(&Value::Null, &mut rows)?;
    assert_eq!(rows[directory], saved);
    Ok(())
}

#[test]
fn undo_and_fork_never_reuse_a_sibling_summary() -> Result<()> {
    let mut db = mixed::world(Engine::memory(), layers::FORMAT)?;
    post(&mut db, 3, true, Some(trial()))?;
    db.request(json!({"op":"fork","name":"side","node":1}))?;
    for (branch, label, count) in [("main", "房租", 5), ("side", "留学", 2)] {
        let (candidate, mut out) = boundary::on_branch(&mut db, branch, count, Some(trial()))?;
        out.journal.as_mut().unwrap().deliveries[0].audience["listener"]["context_cues"] =
            json!({"topic/1":[label]});
        db.settle(candidate, out, false)?;
    }
    let pos = db.request(json!({"op":"info"}))?["branches"]["main"].clone();
    db.request(json!({"op":"undo","branch":"main","expected":pos}))?;
    post(&mut db, 1, true, Some(trial()))?;
    for (node, count) in [(1, 3), (2, 8), (3, 5), (4, 4)] {
        let mut rows = snapshot(&mut db, node)?;
        let directory = format!("{ROOT}recall/1");
        let saved = rows.as_object_mut().unwrap().remove(&directory).unwrap();
        assert_eq!(saved["observations/rows"]["0"]["count"], count);
        crate::recall::refresh(&Value::Null, &mut rows)?;
        assert_eq!(rows[directory], saved);
    }
    Ok(())
}

#[test]
#[ignore = "opt-in cross-language query test with engine/.venv"]
fn indexed_query_matches_full_scan() -> Result<()> {
    let mut db = mixed::world(Engine::memory(), layers::FORMAT)?;
    let mut samples = Vec::new();
    for count in [32, 31, 2, 32, 31, 1, 32] {
        let (candidate, mut out) = prepare(&mut db, count, true, Some(trial()))?;
        for delivery in &mut out.journal.as_mut().unwrap().deliveries {
            delivery.audience["listener"]["context_cues"] = json!({"topic/1":["房租"]});
        }
        let node = number(&db.settle(candidate, out, false)?["result"]["node"])?;
        samples.push(json!({"state":db.request(json!({"op":"read","node":node}))?,"rows":snapshot(&mut db,node)?}));
    }
    query_probe("tests.compiler.precision_tail_query", &samples)
}

pub(super) fn query_probe(module: &str, samples: &[Value]) -> Result<()> {
    use std::process::{Command, Stdio};
    let engine = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../engine");
    let mut child = Command::new(engine.join(".venv/bin/python"))
        .current_dir(&engine)
        .args(["-B", "-m", module])
        .stdin(Stdio::piped())
        .spawn()?;
    serde_json::to_writer(child.stdin.take().unwrap(), samples)?;
    assert!(child.wait()?.success());
    Ok(())
}
