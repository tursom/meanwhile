//! D12: observable journal effects of one approved batch, through real candidates.
use super::*;
use crate::Intent;

fn request(db: &mut Engine, branch: &str, topics: &[bool]) -> Result<Intent> {
    let info = db.request(json!({"op":"info"}))?;
    let mut req = intent(0)?;
    req.branch = branch.into();
    req.expected = serde_json::from_value(info["branches"][branch].clone())?;
    req.request_id = format!("trial{}", info["next"]);
    req.payload["topics"] = json!(topics);
    Ok(req)
}

fn play(db: &mut Engine, req: Intent, preview: bool) -> Result<Value> {
    let topics: Vec<bool> = serde_json::from_value(req.payload["topics"].clone())?;
    settle_at(db, req, None, preview, |data| {
        expand(data, topics.len());
        for (i, topic) in topics.iter().enumerate() {
            if *topic {
                cue(data, i);
            }
        }
    })
}

fn expected(count: u64) -> Value {
    if count == 0 {
        return json!({});
    }
    let entries: Vec<_> = (0..count)
        .map(|i| {
            json!({"logical_event":format!("frame:{i}"),
        "at":null,"result":{"f3":true}})
        })
        .collect();
    json!({"f4":entries})
}

#[test]
fn shared_receipt_sequences_match_after_every_batch() -> Result<()> {
    let cases: Vec<Value> = serde_json::from_str(include_str!("../precision_cases.json"))?;
    for case in cases {
        let mut db = install_on(Engine::memory(), number(&case["prior"])?, RULE)?;
        let batches: Vec<Vec<bool>> = serde_json::from_value(case["batches"].clone())?;
        assert_eq!(batches.len(), case["counts"].as_array().unwrap().len());
        for (i, topics) in batches.iter().enumerate() {
            let req = request(&mut db, "main", topics)?;
            let node = number(&play(&mut db, req, false)?["result"]["node"])?;
            assert_eq!(
                journals(&mut db, node)?,
                expected(number(&case["counts"][i])?)
            );
        }
    }
    Ok(())
}

#[test]
fn full_journal_aborts_the_whole_candidate_but_not_a_miss() -> Result<()> {
    let mut db = install_on(Engine::memory(), 2, RULE)?;
    for i in 1..=32 {
        let req = request(&mut db, "main", &[true, true])?;
        play(&mut db, req, false)?;
        assert_eq!(journals(&mut db, i)?, expected(i));
    }
    let before = db.request(json!({"op":"info"}))?;
    for preview in [true, false] {
        let req = request(&mut db, "main", &[true])?;
        assert!(matches!(
            play(&mut db, req, preview),
            Err(Error::Invalid("frame journal full"))
        ));
        assert_eq!(db.request(json!({"op":"info"}))?, before);
    }
    let req = request(&mut db, "main", &[false])?;
    play(&mut db, req, false)?;
    assert_eq!(journals(&mut db, 33)?, expected(32));
    assert_eq!(
        db.request(json!({"op":"read","node":33,"section":"private",
        "path":[format!("{ROOT}/observations/next")]}))?,
        67
    );
    Ok(())
}

#[test]
fn a_miss_still_binds_the_request_identity() -> Result<()> {
    let mut db = install_on(Engine::memory(), 2, RULE)?;
    let miss = request(&mut db, "main", &[false])?;
    let changed = request(&mut db, "main", &[true])?;
    let retry = request(&mut db, "main", &[false])?;
    let done = play(&mut db, miss, false)?;
    assert!(matches!(db.begin(changed), Err(Error::Conflict(_))));
    assert_eq!(db.begin(retry)?.inputs()["result"], done["result"]);
    assert_eq!(journals(&mut db, 1)?, expected(0));
    assert_eq!(db.request(json!({"op":"info"}))?["next"], 2);
    Ok(())
}

#[test]
fn guard_and_closed_write_set_are_checked_before_append() -> Result<()> {
    let mut rows = expected(1);
    let report = run_window(vec![frame(15)])?;
    let mut spec = compiled()["effect"].clone();
    spec["guard_ast"] = false.into();
    append(&spec, &report, &mut rows)?;
    assert_eq!(rows, expected(1));
    for (key, value) in [
        ("append_to", json!("other")),
        ("fields", json!(["f0"])),
        ("max_entries", json!(33)),
    ] {
        let mut bad = compiled()["effect"].clone();
        bad[key] = value;
        assert!(append(&bad, &report, &mut rows).is_err());
        assert_eq!(rows, expected(1));
    }
    Ok(())
}

#[cfg(feature = "sqlite")]
#[test]
fn reopen_fork_and_request_replay_are_independent_of_content() -> Result<()> {
    let dir = tempfile::tempdir()?;
    let path = dir.path().join("trial.sqlite");
    let mut db = install_on(Engine::sqlite(&path, true)?, 2, RULE)?;
    let first = request(&mut db, "main", &[true, true])?;
    let retry = request(&mut db, "main", &[true, true])?;
    let denied = request(&mut db, "main", &[true, true])?;
    let changed = request(&mut db, "main", &[false])?;
    let done = play(&mut db, first, false)?;
    db.request(json!({"op":"fork","node":1,"name":"side"}))?;
    drop(db);
    let mut db = Engine::sqlite(path, false)?;
    assert!(matches!(
        db.begin(denied),
        Err(Error::Invalid("precision projection revoked"))
    ));
    db.activity_grant = true;
    assert_eq!(db.begin(retry)?.inputs()["result"], done["result"]);
    assert!(matches!(db.begin(changed), Err(Error::Conflict(_))));
    assert_eq!(db.request(json!({"op":"info"}))?["next"], 2);
    let req = request(&mut db, "side", &[true, true])?;
    play(&mut db, req, false)?;
    assert_eq!(journals(&mut db, 2)?, expected(2));
    assert_eq!(journals(&mut db, 1)?, expected(1));
    assert_eq!(
        db.request(json!({"op":"info"}))?["branches"]["main"]["head"],
        1
    );
    Ok(())
}
