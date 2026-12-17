use meanwhile_blueprint::{CompiledCompSchema, CompiledPackSet, ComponentRole, TargetKind};
use meanwhile_model::{
    CompTypeId, Edge, EdgeId, EntityId, EntityRef, ErrorCode, Generation, Hash32, Node, NodeId,
    OverlayId, Revision, ScopeId, Seq, Value,
};
use meanwhile_store::{
    BridgeSpec, DeliveryRecord, Direction, IndexHit, ManageCommand::*, OutboxEntry, PatchOp,
    Receipt, ScopedChangeSet, Snapshot, WorldStore,
};
use std::collections::{BTreeMap, BTreeSet};
use std::sync::{Arc, Barrier};

mod graph {
    include!("graph.rs");
}
mod history {
    include!("history.rs");
}
mod indexes {
    include!("indexes.rs");
}

fn scope() -> ScopeId {
    ScopeId("a".into())
}
fn nid(name: &str) -> NodeId {
    NodeId(name.to_owned())
}
fn store() -> Backend {
    Backend::new(&CompiledPackSet::default(), vec![])
}
fn snapshot(db: &dyn WorldStore) -> Box<dyn Snapshot> {
    db.open_snapshot("main", None).unwrap()
}
#[test]
fn initial_nodes_receipt_round_trip() {
    let db = store();
    let nodes = BTreeMap::from([(scope(), BTreeSet::from([nid("clock")]))]);
    let rev = meanwhile_store::initialize_nodes(&db, nodes).unwrap();
    let receipt = db.get_receipt("").unwrap().unwrap();
    assert_eq!(receipt.revision, rev);
    assert_eq!(receipt.payload, Value::Null);
}
fn receipt(request: &str) -> Receipt {
    Receipt {
        request_id: request.into(),
        request_digest: Hash32([42; 32]),
        revision: Revision(888),
        payload: Value::List(vec![Value::Int(888), Value::Str(request.to_owned())]),
    }
}
fn put(id: &str, value: i64) -> PatchOp {
    PatchOp::PutNode {
        scope: scope(),
        node: Node {
            id: nid(id),
            generation: Generation(1),
            components: BTreeMap::from([(CompTypeId(0), Value::Int(value))]),
        },
    }
}
fn notify() -> OutboxEntry {
    OutboxEntry {
        scope: scope(),
        kind: "delivery_notify".into(),
        entity: None,
        payload: Value::Int(7),
        revision: Revision(999),
        outbox_seq: 55,
    }
}
fn changes(patches: Vec<PatchOp>) -> ScopedChangeSet {
    ScopedChangeSet {
        patches,
        outbox: vec![],
    }
}
fn commit(db: &dyn WorldStore, patches: Vec<PatchOp>) -> Revision {
    let head = snapshot(db).revision();
    db.commit(
        "main",
        head,
        changes(patches),
        receipt(&format!("req-{}", head.0)),
    )
    .unwrap()
}
fn field<'a>(value: &'a Value, key: &str) -> &'a Value {
    let Value::Map(fields) = value else {
        panic!("expected a map: {value:?}")
    };
    &fields[key]
}

#[test]
fn pinned_packs_and_bridges_survive_store_drop() {
    let packs = CompiledPackSet {
        pack_order: vec![("b".into(), 4), ("a".into(), 1)],
        pack_digest: Hash32([7; 32]),
        ..Default::default()
    };
    let bridges = vec![BridgeSpec {
        id: "b".into(),
        from_scope: scope(),
        to_scope: ScopeId("b".into()),
        channel: "c".into(),
        allowed_fields: BTreeSet::from(["x".into()]),
    }];
    let db = Backend::new(&packs, bridges.clone());
    let snap = snapshot(&db);
    drop(db);
    assert_eq!(snap.revision(), Revision(0));
    assert_eq!(
        snap.locked_packs(),
        &[
            ("b".into(), 4, packs.pack_digest),
            ("a".into(), 1, packs.pack_digest)
        ]
    );
    assert_eq!(snap.bridges(), bridges);
    assert_eq!(snap.scope_root_hash(&scope()).unwrap(), None);
    assert_eq!(snap.read_node(&scope(), &nid("x")).unwrap(), None);
}

#[test]
fn receipt_replay_precedes_cas_and_never_reapplies() {
    let db = store();
    let mut batch = changes(vec![put("x", 1)]);
    batch.outbox = vec![notify(), notify()];
    let mut r = receipt("once");
    let rev = db.commit("main", Revision(0), batch, r.clone()).unwrap();
    assert_eq!(rev, Revision(1));
    commit(&db, vec![put("x", 2)]);
    let count = db.block_count();
    let mut replay = r.clone();
    replay.payload = Value::Null;
    assert_eq!(
        db.commit("main", Revision(0), changes(vec![put("x", 3)]), replay)
            .unwrap(),
        rev
    );
    r.revision = rev;
    assert_eq!(db.get_receipt("once").unwrap(), Some(r.clone()));
    r.request_digest = Hash32([0; 32]);
    assert_eq!(
        db.commit("main", rev, changes(vec![]), r).unwrap_err().code,
        ErrorCode::IdempotencyConflict
    );
    assert_eq!(snapshot(&db).revision(), Revision(2));
    assert_eq!(db.block_count(), count);
    let log = db.outbox();
    assert_eq!(log.len(), 2);
    for (i, item) in log.iter().enumerate() {
        assert_eq!(item.outbox_seq, i as u64 + 1);
        assert_eq!(item.revision, rev);
        assert_eq!(item.payload, Value::Int(7));
    }
}

#[test]
fn invalid_receipt_or_outbox_never_publishes_or_consumes_a_sequence() {
    let db = store();
    let before = db.block_count();
    let mut temporary = receipt("retry");
    temporary.payload = Value::Map(BTreeMap::from([(
        "nested".into(),
        Value::List(vec![Value::Ref(EntityRef::Ephemeral {
            overlay: OverlayId(1),
            id: EntityId::Node(nid("x")),
        })]),
    )]));
    let unknown = OutboxEntry {
        kind: "index_upser".into(),
        ..notify()
    };
    for (r, last, code) in [
        (temporary, notify(), ErrorCode::EphemeralWriteForbidden),
        (receipt("retry"), unknown, ErrorCode::SchemaInvalid),
    ] {
        let mut batch = changes(vec![put("x", 1)]);
        batch.outbox = vec![notify(), last];
        assert_eq!(
            db.commit("main", Revision(0), batch, r).unwrap_err().code,
            code
        );
        assert_eq!(snapshot(&db).revision(), Revision(0));
        assert_eq!(db.block_count(), before);
        assert_eq!(db.get_receipt("retry").unwrap(), None);
        assert!(db.outbox().is_empty());
    }
    let mut batch = changes(vec![put("x", 1)]);
    batch.outbox.push(notify());
    db.commit("main", Revision(0), batch, receipt("retry"))
        .unwrap();
    assert_eq!(db.outbox()[0].outbox_seq, 1);
}

#[test]
fn racing_writers_have_one_publication_and_consistent_replays() {
    for identical in [true, false] {
        let db = store();
        let pinned = snapshot(&db);
        let barrier = Arc::new(Barrier::new(8));
        let writers: Vec<_> = (0..8)
            .map(|i| {
                let db = db.clone();
                let barrier = barrier.clone();
                std::thread::spawn(move || {
                    let request = if identical {
                        receipt("same")
                    } else {
                        receipt(&i.to_string())
                    };
                    let mut batch = changes(vec![put("x", 1)]);
                    batch.outbox.push(notify());
                    barrier.wait();
                    db.commit("main", Revision(0), batch, request)
                })
            })
            .collect();
        let mut won = 0;
        for writer in writers {
            match writer.join().unwrap() {
                Ok(rev) => {
                    assert_eq!(rev, Revision(1));
                    won += 1;
                }
                Err(err) => assert_eq!(err.code, ErrorCode::VersionConflict),
            }
        }
        assert_eq!(won, if identical { 8 } else { 1 });
        assert_eq!(db.outbox().len(), 1);
        assert!(pinned.read_node(&scope(), &nid("x")).unwrap().is_none());
        assert!(snapshot(&db)
            .read_node(&scope(), &nid("x"))
            .unwrap()
            .is_some());
    }
}

#[test]
fn ten_thousand_nodes_one_change_writes_at_most_four_blocks() {
    let db = store();
    commit(&db, (0..10_000).map(|i| put(&i.to_string(), i)).collect());
    let before = db.block_count();
    assert!(before > 64);
    let pinned = snapshot(&db);
    let set = |value| PatchOp::SetComponent {
        scope: scope(),
        entity: EntityId::Node(nid("5087")),
        comp: CompTypeId(0),
        value: Value::Int(value),
    };
    commit(&db, vec![set(-1)]);
    let written = db.block_count() - before;
    assert!((3..=4).contains(&written), "wrote {written} new blocks");
    let changed = snapshot(&db);
    assert_ne!(
        pinned.scope_root_hash(&scope()).unwrap(),
        changed.scope_root_hash(&scope()).unwrap()
    );
    for i in 0..10_000 {
        let id = nid(&i.to_string());
        let old = pinned.read_node(&scope(), &id).unwrap().unwrap();
        let new = changed.read_node(&scope(), &id).unwrap().unwrap();
        assert_eq!(old.components[&CompTypeId(0)], Value::Int(i));
        if i == 5087 {
            assert_eq!(new.components[&CompTypeId(0)], Value::Int(-1));
        } else {
            assert_eq!(old, new);
        }
    }
    let before = db.block_count();
    commit(&db, vec![set(5087)]);
    assert_eq!(
        db.block_count() - before,
        1,
        "only the new revision root is unique"
    );
    assert_eq!(
        pinned.scope_root_hash(&scope()).unwrap(),
        snapshot(&db).scope_root_hash(&scope()).unwrap()
    );
}

#[test]
fn hamt_split_collapse_and_deterministic_roots() {
    let db = store();
    let reference = store();
    commit(
        &reference,
        (0..120).map(|i| put(&i.to_string(), i)).collect(),
    );
    commit(
        &db,
        (0..6000).rev().map(|i| put(&i.to_string(), i)).collect(),
    );
    let pinned = snapshot(&db);
    commit(
        &db,
        (120..6000)
            .map(|i| PatchOp::DeleteNode {
                scope: scope(),
                id: nid(&i.to_string()),
            })
            .collect(),
    );
    assert_eq!(
        snapshot(&db).scope_root_hash(&scope()).unwrap(),
        snapshot(&reference).scope_root_hash(&scope()).unwrap()
    );
    assert!(pinned.read_node(&scope(), &nid("5999")).unwrap().is_some());
    assert!(snapshot(&db)
        .read_node(&scope(), &nid("5999"))
        .unwrap()
        .is_none());
}
