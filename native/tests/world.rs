use meanwhile_native::{Engine, Error};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};

fn start() -> Value {
    let mut rows = json!({});
    for i in 0..1200 {
        rows[i.to_string()] = json!({"n":i});
    }
    json!({"op":"start","save_id":"abc","state":{"actors":rows,"step":0,"a":2,"null":null,
        "graph":{"nodes":[{"id":"a","gen":1,"type":"actor","attrs":{}},{"id":"b","gen":1,"type":"actor","attrs":{"price":4}}],
        "edges":[{"id":"e","gen":1,"type":"route","source":{"id":"a","gen":1},"target":{"id":"b","gen":1},"attrs":{}}]}}})
}
fn commit() -> Value {
    json!({"op":"commit","turn":{"branch":"main","expected":{"head":0,"revision":0},"request_id":"one",
        "edits":[{"op":"set","path":["a"],"value":3},
        {"op":"set","path":["actors","1201"],"value":null},
        {"op":"delete","path":["actors","0"]},
        {"op":"set_private","path":["note"],"value":"private"},
        {"op":"calculate","path":["actors","300","n"],"expr":{"op":"mul","args":[{"field":"a"},3]},"inputs":{"a":["a"]}},
        {"op":"query","path":["total"],"graph":["graph"],"plan":{"op":"aggregate","node":{"id":"a","gen":1},"spec":{"reducer":"sum","field":"price"}}}],
        "result":{"rendered":"你好。","text":"step 1\n你好。\n"}}})
}

fn contract(db: &mut Engine) {
    let opening = start();
    db.request(opening.clone()).unwrap();
    let mut preview = commit();
    preview["op"] = json!("preview");
    let trial = db.request(preview).unwrap();
    assert_eq!(db.request(json!({"op":"info"})).unwrap()["next"], 1);
    assert!(db
        .request(json!({"op":"receipt","request_id":"one"}))
        .is_err());
    let receipt = db.request(commit()).unwrap();
    assert_eq!(receipt["result"], trial["result"]);
    assert_eq!(
        db.request(json!({"op":"read","node":0})).unwrap(),
        opening["state"]
    );
    assert_eq!(
        db.request(json!({"op":"read","node":1,"section":"private"}))
            .unwrap(),
        json!({"note":"private"})
    );
    let state = db.request(json!({"op":"read","node":1})).unwrap();
    assert_eq!(state["step"], 1);
    assert_eq!(state["total"]["value"], 4);
    assert_eq!(state["actors"]["300"]["n"], 6);
    assert!(state["actors"].get("0").is_none());
    assert_eq!(state["actors"].get("1201"), Some(&Value::Null));
    assert_eq!(
        db.request(json!({"op":"batch","node":1,"paths":[["a"],["actors","300","n"]]}))
            .unwrap(),
        json!([3, 6])
    );
    db.request(json!({"op":"fork","name":"other","node":1}))
        .unwrap();
    db.request(json!({"op":"tag","name":"then","node":1}))
        .unwrap();
    db.request(json!({"op":"undo","branch":"main","expected":{"head":1,"revision":1}}))
        .unwrap();
    let replay = db.request(commit()).unwrap();
    assert_eq!(replay["replayed"], true);
    assert_eq!(replay["result"], receipt["result"]);
    let mut stale = commit();
    stale["turn"]["request_id"] = json!("two");
    assert!(matches!(db.request(stale.clone()), Err(Error::Conflict(_))));
    stale["turn"]["expected"]["revision"] = json!(2);
    assert_eq!(db.request(stale).unwrap()["result"]["node"], 2);
    let mut bad = commit();
    bad["turn"]["branch"] = json!("other");
    assert!(matches!(db.request(bad), Err(Error::Conflict(_))));
    let info = db.request(json!({"op":"info"})).unwrap();
    assert_eq!(info["branches"]["other"]["head"], 1);
    assert_eq!(info["tags"]["then"], 1);
    assert_eq!(info["branches"]["main"], json!({"head":2,"revision":3}));
}

#[test]
fn memory_contract() {
    contract(&mut Engine::memory());
}

#[test]
fn incomplete_graph_cannot_publish() {
    let mut db = Engine::memory();
    let mut opening = start();
    opening["state"]["graph"]["edges"][0]["attrs"] = json!({"weight":50});
    opening["state"]["graph"]["edges"][0]["attrs"]["bidirectional"] = json!(true);
    db.request(opening).unwrap();
    let mut request = commit();
    request["turn"]["edits"][5]["plan"] = json!({"op":"propagate","batch_hops":1,"seeds":{"a":100},
        "spec":{"transfer":{"scale":100},"frontier":{"max_hops":3,"max_visited_nodes":10}}});
    assert!(matches!(
        db.request(request),
        Err(Error::Invalid("incomplete graph result"))
    ));
    assert_eq!(db.request(json!({"op":"info"})).unwrap()["next"], 1);
    assert_eq!(
        db.request(json!({"op":"read","node":0,"path":["a"]}))
            .unwrap(),
        2
    );
}

#[test]
fn typed_values_and_duplicate_paths() {
    let mut db = Engine::memory();
    let original = json!({"step":0,"data":[null,true,1,1.0,-0.0,u64::MAX]});
    db.request(json!({"op":"start","save_id":"typed","state":original}))
        .unwrap();
    let loaded = db.request(json!({"op":"read","node":0})).unwrap();
    assert_eq!(loaded.to_string(), original.to_string());
    let mut bad = commit();
    bad["turn"]["edits"] =
        json!([{"op":"set","path":["data"],"value":1},{"op":"delete","path":["data","x"]}]);
    assert!(matches!(
        db.request(bad),
        Err(Error::Invalid("overlapping edits"))
    ));
}

fn transfer() -> Vec<u8> {
    let mut b = Vec::new();
    for row in [
        json!({"format":"meanwhile.transfer/1","save_id":"x","active":"a","active_revision":1,"branches":{"a":{"head":3,"revision":2}},"tags":{},"preferences":{}}),
        json!({"node":0,"parent":null,"step":0,"state":{"step":0},"private":{},"summary":{"step":0}}),
        json!({"node":3,"parent":0,"step":1,"state":{"step":1},"private":{"secret":42},"summary":{"step":1}}),
        json!({"request_id":"old","digest":"abc","result":{"node":3,"text":"unrelated","rendered":"xyz"}}),
    ] {
        b.extend(row.to_string().bytes());
        b.push(b'\n');
    }
    let checksum = hex::encode(Sha256::digest(&b));
    b.extend(
        json!({"sha256":checksum,"nodes":2,"receipts":1})
            .to_string()
            .bytes(),
    );
    b.push(b'\n');
    b
}

#[test]
fn import_is_atomic() {
    let mut db = Engine::memory();
    check_import(&mut db);
}

fn check_import(db: &mut Engine) {
    let data = transfer();
    let mut bad = data.clone();
    bad[12] = b' ';
    assert!(db.import(bad.as_slice()).is_err());
    assert!(db.import(&data[..data.len() - 1]).is_err());
    assert_eq!(db.import(data.as_slice()).unwrap()["next"], 4);
    assert_eq!(db.request(json!({"op":"node_count"})).unwrap(), 2);
    assert_eq!(db.request(json!({"op":"check_timeline"})).unwrap(), 2);
    assert!(db.import(data.as_slice()).is_err());
    assert_eq!(
        db.request(json!({"op":"read","section":"private","node":3}))
            .unwrap()["secret"],
        42
    );
    assert_eq!(
        db.request(json!({"op":"receipt","request_id":"old"}))
            .unwrap()["text"],
        "unrelated"
    );
}

fn pages(db: &mut Engine) {
    let start = json!({"op":"start", "state":{"step":0},"save_id":"pages"});
    assert_eq!(db.request(start).unwrap()["node_count"], 1);
    for i in 0..260 {
        let request = json!({"op":"commit","turn":{"branch":"main","expected":{"head":i,"revision":i},
            "request_id":i.to_string(),"summary":{"timeline":{"step":i+1}}}});
        db.request(request).unwrap();
    }
    assert_eq!(db.request(json!({"op":"node_count"})).unwrap(), 261);
    assert_eq!(db.request(json!({"op":"check_timeline"})).unwrap(), 261);
    assert!(db.request(json!({"op":"nodes"})).is_err());
    for bad in [0, 257] {
        assert!(db.request(json!({"op":"node_page","limit":bad})).is_err());
    }
    for reverse in [false, true] {
        let mut cursor = Value::Null;
        let mut ids = Vec::new();
        loop {
            let page = db
                .request(json!({"op":"node_page","reverse":reverse,"limit":19,
                "summaries":true,"cursor":cursor}))
                .unwrap();
            let rows = page["rows"].as_array().unwrap();
            assert!(!rows.is_empty() && rows.len() <= 19);
            for row in rows {
                let id = row[0].as_u64().unwrap();
                if id != 0 {
                    assert_eq!(row[3]["step"], id);
                }
                ids.push(id);
            }
            cursor = page["next_cursor"].clone();
            if cursor.is_null() {
                break;
            }
        }
        if reverse {
            ids.reverse();
        }
        assert_eq!(ids, (0..=260).collect::<Vec<_>>());
    }
    let request = json!({"op":"node_page","limit":2,"reverse":true,"ancestor":101});
    let page = db.request(request.clone()).unwrap();
    assert_eq!(page["rows"], json!([[101, 100, 101], [100, 99, 100]]));
    let mut more = request;
    more["cursor"] = page["next_cursor"].clone();
    assert_eq!(db.request(more.clone()).unwrap()["rows"][0][0], 99);
    let mut changed = more.clone();
    changed["ancestor"] = json!(100);
    assert!(db.request(changed).is_err());
    db.request(json!({"op":"tag","name":"old","node":8}))
        .unwrap();
    assert!(db.request(more).is_err());
    let mut copy = Engine::memory();
    copy.copy_lineage(db, 10, "other".into()).unwrap();
    assert_eq!(copy.request(json!({"op":"node_count"})).unwrap(), 11);
}

#[test]
fn paged_history() {
    pages(&mut Engine::memory());
    #[cfg(feature = "sqlite")]
    {
        let temp = tempfile::tempdir().unwrap();
        let mut db = Engine::sqlite(temp.path().join("timeline"), true).unwrap();
        db.transaction("write").unwrap();
        pages(&mut db);
        db.transaction("commit").unwrap();
    }
    #[cfg(feature = "lsm")]
    for kind in meanwhile_native::LsmKind::ALL {
        let temp = tempfile::tempdir().unwrap();
        pages(&mut Engine::lsm(temp.path().join("timeline"), true, kind).unwrap());
    }
}

#[cfg(feature = "lsm")]
#[test]
fn lsm_contracts() {
    for kind in meanwhile_native::LsmKind::ALL {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("白夜");
        let open = |create| Engine::lsm(&path, create, kind);
        assert!(open(false).is_err());
        assert!(!path.exists());
        let mut db = open(true).unwrap();
        assert!(open(true).is_err());
        assert!(open(false).is_err());
        contract(&mut db);
        let info = db.request(json!({"op":"info"})).unwrap();
        let mut bad = commit();
        bad["turn"]["expected"] = info["branches"]["main"].clone();
        bad["turn"]["request_id"] = json!("bad");
        bad["turn"]["result"] = json!(false);
        assert!(db.request(bad).is_err());
        drop(db);
        for other in meanwhile_native::LsmKind::ALL {
            if other != kind {
                assert!(Engine::lsm(&path, false, other).is_err());
            }
        }
        let mut db = open(false).unwrap();
        assert_eq!(db.request(json!({"op":"info"})).unwrap(), info);
        assert_eq!(db.request(commit()).unwrap()["replayed"], true);
        assert!(db
            .request(json!({"op":"receipt","request_id":"bad"}))
            .is_err());
        db.flush_lsm().unwrap();
        drop(db);
        let mut db = open(false).unwrap();
        assert_eq!(
            db.request(json!({"op":"nodes"})).unwrap(),
            json!([[0, null, 0], [1, 0, 1], [2, 0, 1]])
        );
        let mut copy = Engine::memory();
        copy.copy_lineage(&mut db, 2, "copy".into()).unwrap();
        assert_eq!(
            copy.request(json!({"op":"nodes"})).unwrap(),
            json!([[0, null, 0], [2, 0, 1]])
        );
        let mut imported = Engine::lsm(dir.path().join("import"), true, kind).unwrap();
        check_import(&mut imported);
    }
}

#[cfg(feature = "sqlite")]
mod sqlite {
    use super::*;
    use rusqlite::Connection;

    #[test]
    fn legacy_decimal_store_is_readable_and_upgrades_without_changing_source() {
        let temp = tempfile::tempdir().unwrap();
        let path = temp.path().join("source.db");
        let mut db = Engine::sqlite(&path, true).unwrap();
        contract(&mut db);
        let mut catalog = db.request(json!({"op":"info"})).unwrap();
        let expected = catalog.clone();
        let receipt = db
            .request(json!({"op":"receipt","request_id":"one"}))
            .unwrap();
        drop(db);
        // Construct the decimal format using the original catalog fields.
        catalog.as_object_mut().unwrap().remove("node_count");
        let raw = Connection::open(&path).unwrap();
        raw.execute_batch("DELETE FROM records WHERE substr(k,1,1) IN (x'46',x'54')")
            .unwrap();
        raw.execute(
            "UPDATE records SET v=? WHERE k=x'43'",
            [meanwhile_codec::encode(10, &catalog).unwrap()],
        )
        .unwrap();
        for id in 0u64..3 {
            let from = [b"N".as_slice(), &id.to_be_bytes()].concat();
            raw.execute(
                "UPDATE records SET k=? WHERE k=?",
                (format!("N{id}").into_bytes(), from),
            )
            .unwrap();
        }
        drop(raw);
        let bytes = std::fs::read(&path).unwrap();
        let mut source = Engine::open_slot(&path, "ro").unwrap();
        assert_eq!(source.request(json!({"op":"node_count"})).unwrap(), 3);
        let page = source
            .request(json!({"op":"node_page","limit":2,"reverse":true}))
            .unwrap();
        assert_eq!(page["rows"], json!([[2, 0, 1], [1, 0, 1]]));
        let mut dest = Engine::sqlite(temp.path().join("new"), true).unwrap();
        assert_eq!(dest.upgrade_nodes(&mut source).unwrap(), expected);
        assert!(dest.upgrade_nodes(&mut source).is_err());
        assert_eq!(
            dest.request(json!({"op":"receipt","request_id":"one"}))
                .unwrap(),
            receipt
        );
        assert_eq!(
            dest.request(json!({"op":"nodes"})).unwrap(),
            source.request(json!({"op":"nodes"})).unwrap()
        );
        assert_eq!(std::fs::read(&path).unwrap(), bytes);
    }

    #[test]
    fn unrelated_generations_are_shared_and_receipt_is_factored() {
        let dir = tempfile::tempdir().unwrap();
        let p = dir.path().join("layout.db");
        let mut db = Engine::sqlite(&p, true).unwrap();
        db.request(json!({"op":"start","save_id":"layout","state":{"step":0,"generations":start()["state"]["actors"],"pose":"sitting"}})).unwrap();
        let raw = Connection::open(&p).unwrap();
        let count = || {
            raw.query_row(
                "SELECT count(*) FROM records WHERE substr(k,1,1)=x'42'",
                [],
                |row| row.get::<_, usize>(0),
            )
            .unwrap()
        };
        let before = count();
        let mut change = commit();
        change["turn"]["edits"] = json!([{"op":"set","path":["pose"],"value":"standing"}]);
        db.request(change).unwrap();
        // step, pose, state directory, rendered. Null summary shared with start.
        assert_eq!(count() - before, 4);
        let bytes: Vec<u8> = raw
            .query_row(
                "SELECT v FROM records WHERE k=?",
                [b"Rone".as_slice()],
                |row| row.get(0),
            )
            .unwrap();
        let saved = meanwhile_codec::decode(12, &bytes).unwrap();
        assert_eq!(saved["parts"], json!(["step 1\n", "\n"]));
        assert!(saved["result"].get("text").is_none() && saved["result"].get("rendered").is_none());
    }
    #[test]
    fn durable_and_no_overwrite() {
        let dir = tempfile::tempdir().unwrap();
        let p = dir.path().join("test.db");
        contract(&mut Engine::sqlite(&p, true).unwrap());
        assert!(Engine::sqlite(&p, true).is_err());
        let mut db = Engine::sqlite(&p, false).unwrap();
        assert_eq!(db.request(commit()).unwrap()["replayed"], true);
        let external = Connection::open(&p).unwrap();
        external
            .execute(
                "UPDATE records SET v=zeroblob(16) WHERE k=x'4e0000000000000001'",
                [],
            )
            .unwrap();
        assert!(db.request(json!({"op":"read","node":1})).is_err());
        let foreign = dir.path().join("other.db");
        Connection::open(&foreign)
            .unwrap()
            .execute_batch("PRAGMA user_version=12;")
            .unwrap();
        assert!(Engine::sqlite(&foreign, false).is_err());
    }
    #[test]
    fn preview_is_read_only_errors_leave_no_blocks() {
        let dir = tempfile::tempdir().unwrap();
        let p = dir.path().join("test.db");
        let mut db = Engine::sqlite(&p, true).unwrap();
        db.request(start()).unwrap();
        let conn = Connection::open(&p).unwrap();
        let count = || {
            conn.query_row("SELECT count(*) FROM records", [], |r| r.get::<_, i64>(0))
                .unwrap()
        };
        let before = count();
        conn.execute_batch("BEGIN IMMEDIATE").unwrap();
        let mut trial = commit();
        trial["op"] = json!("preview");
        db.request(trial).unwrap();
        conn.execute_batch("ROLLBACK").unwrap();
        let mut bad = commit();
        bad["turn"]["result"] = json!(false);
        assert!(db.request(bad).is_err());
        assert_eq!(before, count());
        let mut other = Engine::sqlite(&p, false).unwrap();
        db.request(commit()).unwrap();
        let mut conflict = commit();
        conflict["turn"]["request_id"] = json!("other");
        assert!(matches!(other.request(conflict), Err(Error::Conflict(_))));
        assert_eq!(other.request(commit()).unwrap()["replayed"], true);
    }
}
