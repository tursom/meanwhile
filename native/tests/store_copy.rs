#![cfg(feature = "sqlite")]

use meanwhile_native::{copy_store, store_digest, Engine};
use rusqlite::Connection;
use serde_json::json;

#[test]
fn legacy_sparse_keys_and_unreferenced_blocks_are_preserved() {
    let tmp = tempfile::tempdir().unwrap();
    let source = tmp.path().join("old.sqlite");
    let target = tmp.path().join("copy.sqlite");
    let mut db = Engine::sqlite(&source, true).unwrap();
    db.request(json!({"op":"start", "save_id":"legacy", "state":{}}))
        .unwrap();
    db.request(json!({"op":"commit", "turn":{
        "branch":"main", "expected":{"head":0,"revision":0}, "request_id":"one"
    }}))
    .unwrap();
    let mut catalog = db.request(json!({"op":"info"})).unwrap();
    drop(db);
    catalog.as_object_mut().unwrap().remove("node_count");
    catalog["branches"]["main"]["head"] = json!(91);
    catalog["next"] = json!(92);
    let conn = Connection::open(&source).unwrap();
    conn.execute(
        "UPDATE records SET v=? WHERE k=x'43'",
        [meanwhile_codec::encode(10, &catalog).unwrap()],
    )
    .unwrap();
    conn.execute_batch(
        "DELETE FROM records WHERE k=x'526f6e65' OR substr(k,1,1) IN (x'46',x'54');
        UPDATE records SET k=x'4e30' WHERE k=x'4e0000000000000000';
        UPDATE records SET k=x'4e3931' WHERE k=x'4e0000000000000001';",
    )
    .unwrap();
    let orphan = meanwhile_codec::encode(1, &json!(["unreachable", -0.0])).unwrap();
    let key = [b"B".as_slice(), &meanwhile_codec::address(&orphan).unwrap()].concat();
    conn.execute("INSERT INTO records VALUES (?,?)", (&key, &orphan))
        .unwrap();
    drop(conn);

    let digest = store_digest(&source, "sqlite").unwrap();
    assert_eq!(
        copy_store(&source, &target, "sqlite", "sqlite").unwrap(),
        digest
    );
    let mut copy = Engine::open_slot(&target, "ro").unwrap();
    assert_eq!(copy.request(json!({"op":"info"})).unwrap(), catalog);
    assert_eq!(
        copy.request(json!({"op":"nodes"})).unwrap(),
        json!([[0, null, 0], [91, 0, 1]])
    );
    drop(copy);
    let conn = Connection::open(&target).unwrap();
    let bytes: Vec<u8> = conn
        .query_row("SELECT v FROM records WHERE k=?", [&key], |row| row.get(0))
        .unwrap();
    assert_eq!(bytes, orphan);
    conn.execute("UPDATE records SET v=x'00' WHERE k=?", [&key])
        .unwrap();
    assert!(store_digest(&target, "sqlite").is_err());
}
