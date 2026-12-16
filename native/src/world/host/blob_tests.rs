use super::*;
use crate::storage::Scan;
use std::ops::ControlFlow;

#[test]
fn external_receipts_require_and_share_a_writable_transaction() -> Result<()> {
    let dir = tempfile::tempdir()?;
    let path = dir.path().join("slot");
    let mut db = Engine::open_slot(&path, "blobdb-create")?;
    db.request(json!({"op":"start","save_id":"id","state":{"step":0}}))?;
    let mut other = Engine::open_slot(&path, "blobdb-ro")?;
    let settle = |db: &mut Engine| -> Result<Value> {
        let mut candidate = db.begin(serde_json::from_value(json!({
            "kind":"play", "payload":{}, "request_id":"internal", "branch":"main",
            "expected":{"head":0,"revision":0}
        }))?)?;
        candidate.external_receipt = true;
        let outcome = serde_json::from_value(json!({
            "state":{"step":1}, "private":{}, "summary":{"step":1}, "result":{"rendered":"done"}
        }))?;
        db.settle(candidate, outcome, false)
    };
    assert!(matches!(settle(&mut db), Err(Error::Invalid(_))));
    db.transaction("snapshot")?;
    assert!(matches!(settle(&mut db), Err(Error::Invalid(_))));
    db.transaction("rollback")?;
    let lookup = json!({"op":"lookup_receipt","request_id":"public","digest":"hash"});
    for mode in ["write", "stage"] {
        db.transaction(mode)?;
        let result = settle(&mut db)?["result"].take();
        db.request(
            json!({"op":"record_receipt","request_id":"public","digest":"hash","result":result}),
        )?;
        assert_eq!(db.request(lookup.clone())?, result);
        assert!(other.request(lookup.clone())?.is_null());
        assert_eq!(other.request(json!({"op":"node_count"}))?, 1);
        db.transaction(if mode == "write" {
            "rollback"
        } else {
            "commit"
        })?;
    }
    assert_eq!(other.request(lookup)?["rendered"], "done");
    assert_eq!(other.request(json!({"op":"node_count"}))?, 2);
    assert!(other
        .request(json!({"op":"find_receipt","request_id":"internal"}))?
        .is_null());
    Ok(())
}

#[test]
fn implicit_read_pins_one_snapshot_and_failed_operations_leave_no_edits() -> Result<()> {
    let dir = tempfile::tempdir()?;
    let path = dir.path().join("slot");
    let mut a = Engine::open_slot(&path, "blobdb-create")?;
    let mut b = Engine::open_slot(&path, "blobdb-rw")?;
    a.backend.run(true, |tx| {
        tx.put(b"C", b"base")?;
        tx.put(b"N1", b"old")
    })?;
    a.backend.run(false, |tx| {
        b.backend.run(true, |writer| {
            writer.put(b"N1", b"new")?;
            writer.put(b"N2", b"added")
        })?;
        assert_eq!(tx.required(b"N1")?, b"old");
        let mut count = 0;
        tx.scan(
            Scan {
                start: b"N",
                end: b"O",
                reverse: true,
            },
            &mut |k, v| {
                assert_eq!((k, v), (b"N1".as_slice(), b"old".as_slice()));
                count += 1;
                Ok(ControlFlow::Continue(()))
            },
        )?;
        assert_eq!(count, 1);
        Ok(())
    })?;
    for mode in ["stage", "write"] {
        a.transaction(mode)?;
        a.backend.run(true, |tx| tx.put(b"N1", b"pending"))?;
        let failed = a.backend.run(true, |tx| {
            tx.put(b"N1", b"failed")?;
            tx.put(b"N3", b"failed")?;
            Err::<(), _>(Error::Missing)
        });
        assert!(failed.is_err());
        a.backend.run(false, |tx| {
            assert_eq!(tx.required(b"N1")?, b"pending");
            assert!(tx.get(b"N3")?.is_none());
            Ok(())
        })?;
        a.transaction("rollback")?;
    }
    Ok(())
}
