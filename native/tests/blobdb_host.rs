#![cfg(feature = "lsm")]

use meanwhile_native::{Engine, Error, LsmKind, Result};
use serde_json::{json, Value};
use std::{fs::File, path::Path, process::Command, sync::Barrier, thread};

fn create(path: &Path) -> Result<Engine> {
    let mut db = Engine::open_slot(path, "blobdb-create")?;
    db.transaction("write")?;
    db.request(json!({"op":"start","save_id":"world","state":{"step":0}}))?;
    db.transaction("commit")?;
    Ok(db)
}

fn turn(id: &str, head: u64) -> Value {
    json!({"op":"commit","turn":{"branch":"main","expected":{"head":head,"revision":head},
        "request_id":id,"edits":[{"op":"set","path":["value"],"value":id}]}})
}

fn receipt(id: &str) -> Value {
    json!({"op":"find_receipt","request_id":id})
}

#[test]
fn directory_ownership() -> Result<()> {
    const CHILD: &str = "MEANWHILE_TEST_LOCKED_SLOT";
    if let Some(path) = std::env::var_os(CHILD) {
        for mode in ["blobdb-ro", "blobdb-rw"] {
            assert!(matches!(
                Engine::open_slot(Path::new(&path), mode),
                Err(Error::Conflict(_))
            ));
        }
        return Ok(());
    }
    let dir = tempfile::tempdir()?;
    let path = dir.path().join("白夜.blobdb");
    assert!(Engine::open_slot(&path, "blobdb-rw").is_err());
    assert!(!path.exists());
    assert!(Engine::open_slot(dir.path(), "blobdb-create").is_err());
    let mut owner = create(&path)?;
    assert!(Engine::open_slot(&path, "blobdb-create").is_err());
    let mut reader = Engine::open_slot(&dir.path().join("./白夜.blobdb"), "blobdb-ro")?;
    reader.transaction("snapshot")?;
    owner.transaction("write")?;
    owner.request(turn("lost", 0))?;
    drop(owner);
    let marker = File::open(path.join("WORLDSTORE"))?;
    assert!(marker.try_lock().is_err());
    assert!(Engine::lsm(&path, false, LsmKind::BlobDb).is_err());
    assert!(Command::new(std::env::current_exe()?)
        .args(["--exact", "directory_ownership"])
        .env(CHILD, &path)
        .status()?
        .success());
    drop(reader);
    marker.try_lock().unwrap();
    assert!(Engine::open_slot(&path, "blobdb-ro").is_err());
    drop(marker);
    let mut direct = Engine::lsm(&path, false, LsmKind::BlobDb)?;
    assert!(direct.transaction("read").is_err());
    assert!(Engine::open_slot(&path, "blobdb-rw").is_err());
    assert!(direct.request(receipt("lost"))?.is_null());
    drop(direct);
    Engine::open_slot(&path, "blobdb-ro")?;
    Ok(())
}

#[test]
fn pinned_reads_scans_and_write_protection() -> Result<()> {
    let dir = tempfile::tempdir()?;
    let path = dir.path().join("slot");
    let mut writer = create(&path)?;
    let mut ro = Engine::open_slot(&path, "blobdb-ro")?;
    let mut rw = Engine::open_slot(&path, "blobdb-rw")?;
    for action in ["write", "stage", "group", "commit", "rollback"] {
        assert!(ro.transaction(action).is_err());
    }
    assert!(ro.request(turn("bad", 0)).is_err());
    ro.transaction("snapshot")?;
    rw.transaction("read")?;
    writer.request(turn("first", 0))?;
    writer.request(turn("second", 1))?;
    for reader in [&mut ro, &mut rw] {
        assert!(reader.transaction("write").is_err());
        assert!(reader.request(turn("bad", 0)).is_err());
        let mut preview = turn("preview", 0);
        preview["op"] = json!("preview");
        assert_eq!(reader.request(preview)?["published"], false);
        assert_eq!(reader.request(json!({"op":"check_timeline"}))?, 1);
        for reverse in [false, true] {
            let page = reader.request(json!({"op":"node_page","reverse":reverse,"limit":2}))?;
            assert_eq!(page["rows"], json!([[0, null, 0]]));
        }
        assert!(reader.request(receipt("first"))?.is_null());
        assert!(reader.request(json!({"op":"read","node":1})).is_err());
        reader.transaction("commit")?;
        assert_eq!(reader.request(json!({"op":"check_timeline"}))?, 3);
        assert_eq!(reader.request(receipt("second"))?["node"], 2);
    }
    Ok(())
}

#[test]
fn nested_groups_rollback_and_failed_commands() -> Result<()> {
    let dir = tempfile::tempdir()?;
    let path = dir.path().join("slot");
    let mut writer = create(&path)?;
    let mut reader = Engine::open_slot(&path, "blobdb-ro")?;
    writer.transaction("write")?;
    assert!(writer.transaction("accept").is_err());
    writer.request(turn("first", 0))?;
    writer.transaction("group")?;
    writer.request(turn("second", 1))?;
    writer.transaction("group")?;
    writer.request(turn("third", 2))?;
    writer.transaction("accept")?;
    assert_eq!(writer.request(json!({"op":"check_timeline"}))?, 4);
    writer.transaction("discard")?;
    assert!(writer.request(receipt("third"))?.is_null());
    let mut bad = turn("failed", 1);
    bad["turn"]["result"] = json!(false);
    assert!(writer.request(bad).is_err());
    writer.transaction("group")?;
    writer.request(turn("other", 1))?;
    writer.transaction("accept")?;
    assert_eq!(writer.request(json!({"op":"check_timeline"}))?, 3);
    assert_eq!(reader.request(json!({"op":"check_timeline"}))?, 1);
    writer.transaction("commit")?;
    writer.transaction("write")?;
    writer.request(turn("rolled_back", 2))?;
    writer.transaction("rollback")?;
    for id in ["second", "third", "failed", "rolled_back"] {
        assert!(reader.request(receipt(id))?.is_null());
    }
    assert_eq!(
        reader.request(json!({"op":"read","node":2}))?["value"],
        "other"
    );
    Ok(())
}

#[test]
fn racing_stages_publish_exactly_once() -> Result<()> {
    let dir = tempfile::tempdir()?;
    let path = dir.path().join("slot");
    drop(create(&path)?);
    let barrier = Barrier::new(4);
    let winners = thread::scope(|scope| {
        let racers: Vec<_> = (0..4)
            .map(|i| {
                let (path, barrier) = (&path, &barrier);
                scope.spawn(move || -> Result<bool> {
                    let staged = Engine::open_slot(path, "blobdb-rw").and_then(|mut db| {
                        db.transaction("stage")?;
                        db.request(turn(&i.to_string(), 0))?;
                        Ok(db)
                    });
                    barrier.wait();
                    let mut db = staged?;
                    assert!(db.transaction("group").is_err());
                    let won = match db.transaction("commit") {
                        Ok(()) => true,
                        Err(Error::Conflict(_)) => false,
                        Err(e) => return Err(e),
                    };
                    assert_eq!(db.request(receipt(&i.to_string()))?.is_object(), won);
                    Ok(won)
                })
            })
            .collect();
        racers
            .into_iter()
            .filter_map(|t| t.join().unwrap().unwrap().then_some(()))
            .count()
    });
    assert_eq!(winners, 1);
    let mut db = Engine::open_slot(&path, "blobdb-rw")?;
    assert_eq!(db.request(json!({"op":"check_timeline"}))?, 2);
    db.transaction("stage")?;
    db.request(turn("conflict", 1))?;
    let mut other = Engine::open_slot(&path, "blobdb-rw")?;
    other.request(
        json!({"op":"record_receipt","request_id":"only","digest":"hash",
        "result":{"branch":"main","node":1}}),
    )?;
    assert!(db.request(receipt("only"))?.is_null());
    assert!(matches!(db.transaction("commit"), Err(Error::Conflict(_))));
    assert!(db.request(receipt("conflict"))?.is_null());
    assert_eq!(db.request(receipt("only"))?["node"], 1);
    Ok(())
}
