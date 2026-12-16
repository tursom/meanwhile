//! WorldStore references: bounded lookups, legacy compatibility and snapshot isolation.
use meanwhile_native::Engine;
use serde_json::{json, Value};

fn turn(branch: &str, head: u64, revision: u64, id: &str) -> Value {
    json!({"op":"commit", "turn": {"branch":branch, "expected":{"head":head,"revision":revision},
        "request_id":id,"edits":[{"op":"set","path":["value"],"value":id}]}})
}

fn exercise(db: &mut Engine) {
    let start = db
        .request(json!({"op":"start","save_id":"test","state":{}}))
        .unwrap();
    assert_eq!(db.request(json!({"op":"info"})).unwrap(), start);
    db.request(turn("main", 0, 0, "one")).unwrap();
    for op in ["fork", "tag"] {
        for label in ["a", "a/b", "a\u{0}b", "候车室"] {
            let cmd = json!({"op":op,"name":label,"node":1,"compact":true});
            let value = db.request(cmd.clone()).unwrap();
            assert_eq!(value["branches"], json!({"main":{"head":1,"revision":1}}));
            assert_eq!(value["tags"], json!({}));
            assert!(db.request(cmd).is_err());
        }
    }
    let small = db
        .request(json!({"op":"catalog","branch":"候车室","tag":"a"}))
        .unwrap();
    assert_eq!(small["branch_count"], 5);
    assert_eq!(small["tag_count"], 4);
    assert_eq!(small["branches"], json!({"候车室":{"head":1,"revision":0}}));
    assert_eq!(small["tags"], json!({"a":1}));
    let missing = db
        .request(json!({"op":"catalog","branch":"absent","tag":"absent"}))
        .unwrap();
    assert_eq!(missing["branches"], json!({}));
    assert_eq!(missing["tags"], json!({}));
    let page = db.request(json!({"op":"node_page","limit":1})).unwrap();
    let undo = json!({"op":"undo","branch":"a","expected":{"head":1,"revision":0}});
    let updated = db.request(undo.clone()).unwrap();
    assert_eq!(updated["branches"]["a"], json!({"head":0,"revision":1}));
    assert_eq!(updated["branches"]["main"], json!({"head":1,"revision":1}));
    assert_eq!(updated["tags"]["a"], 1);
    assert!(db.request(undo).is_err());
    assert!(db
        .request(json!({"op":"node_page","limit":1,"cursor":page["next_cursor"]}))
        .is_err());
    let draft = turn("a", 0, 1, "side");
    let mut preview = draft.clone();
    preview["op"] = json!("preview");
    assert_eq!(db.request(preview).unwrap()["result"]["revision"], 2);
    assert_eq!(db.request(json!({"op":"info"})).unwrap(), updated);
    assert_eq!(db.request(draft.clone()).unwrap()["result"]["node"], 2);
    assert_eq!(db.request(draft).unwrap()["replayed"], true);
    assert_eq!(db.request(json!({"op":"check_timeline"})).unwrap(), 3);
}

#[test]
fn references_across_backends() {
    exercise(&mut Engine::memory());
    #[cfg(feature = "sqlite")]
    {
        let tmp = tempfile::tempdir().unwrap();
        exercise(&mut Engine::sqlite(tmp.path().join("store"), true).unwrap());
    }
    #[cfg(feature = "lsm")]
    for kind in meanwhile_native::LsmKind::ALL {
        let tmp = tempfile::tempdir().unwrap();
        let path = tmp.path().join("store");
        exercise(&mut Engine::lsm(&path, true, kind).unwrap());
        let mut reopened = Engine::lsm(path, false, kind).unwrap();
        assert_eq!(reopened.request(json!({"op":"check_timeline"})).unwrap(), 3);
        assert_eq!(
            reopened.request(json!({"op":"info"})).unwrap()["branches"]["a"]["head"],
            2
        );
    }
}

#[cfg(feature = "sqlite")]
#[test]
fn legacy_conversion_waits_for_commit_and_preserves_pinned_readers() {
    use rusqlite::Connection;
    let tmp = tempfile::tempdir().unwrap();
    let path = tmp.path().join("store");
    let mut db = Engine::sqlite(&path, true).unwrap();
    exercise(&mut db);
    let old = db.request(json!({"op":"info"})).unwrap();
    drop(db);
    let sql = Connection::open(&path).unwrap();
    let raw = meanwhile_codec::encode(10, &old).unwrap();
    sql.execute_batch("DELETE FROM records WHERE substr(k,1,1) IN (x'46',x'54'); DROP TABLE IF EXISTS branch_history;").unwrap();
    sql.execute("UPDATE records SET v=? WHERE k=x'43'", [&raw])
        .unwrap();
    let read_core = || {
        sql.query_row("SELECT v FROM records WHERE k=x'43'", [], |r| {
            r.get::<_, Vec<u8>>(0)
        })
        .unwrap()
    };
    let mut reader = Engine::open_slot(&path, "ro").unwrap();
    reader.transaction("snapshot").unwrap();
    let mut db = Engine::open_slot(&path, "rw").unwrap();
    assert_eq!(reader.request(json!({"op":"info"})).unwrap(), old);
    let next = turn("main", 1, 1, "new");
    for end in ["rollback", "commit"] {
        assert_eq!(read_core(), raw);
        db.transaction("stage").unwrap();
        db.request(next.clone()).unwrap();
        assert_eq!(db.request(json!({"op":"check_timeline"})).unwrap(), 4);
        db.transaction(end).unwrap();
    }
    let core = meanwhile_codec::decode(10, &read_core()).unwrap();
    assert!(core.get("branches").is_none() && core.get("tags").is_none());
    assert_eq!(core["refs_v1"]["branches"], 5);
    assert_eq!(core["refs_v1"]["tags"], 4);
    assert_eq!(reader.request(json!({"op":"info"})).unwrap(), old);
    assert_eq!(reader.request(json!({"op":"check_timeline"})).unwrap(), 3);
    reader.transaction("commit").unwrap();
    let latest = reader.request(json!({"op":"info"})).unwrap();
    assert_eq!(latest["branches"]["main"]["head"], 3);
    assert_eq!(latest["tags"], old["tags"]);
    reader.transaction("snapshot").unwrap();
    db.request(turn("main", 3, 2, "another")).unwrap();
    assert_eq!(reader.request(json!({"op":"info"})).unwrap(), latest);
    assert_eq!(
        reader.request(json!({"op":"catalog"})).unwrap()["branches"]["main"]["head"],
        3
    );
    reader.transaction("commit").unwrap();
    assert_eq!(
        reader.request(json!({"op":"catalog"})).unwrap()["branches"]["main"]["head"],
        4
    );
    sql.execute("DELETE FROM records WHERE k=x'5461'", [])
        .unwrap();
    assert!(reader.request(json!({"op":"check_timeline"})).is_err());
    assert!(reader.request(json!({"op":"info"})).is_err());
}
