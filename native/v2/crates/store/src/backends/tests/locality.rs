use super::*;
use crate::metrics::{graph_metrics, TRANSACTIONS};
use crate::{Direction, Edge, EdgeId, EntityId, EntityRef};

#[test]
fn persistent_history_keeps_only_genesis_and_one_head() -> Result<()> {
    for scheme in [
        #[cfg(feature = "sqlite")]
        "sqlite",
        #[cfg(feature = "blobdb")]
        "blobdb",
    ] {
        let tmp = tempfile::tempdir().unwrap();
        let uri = format!("{scheme}:{}/db", tmp.path().display());
        let db = open(&uri);
        let count = |db: &PersistentBackend| {
            let cache = db.0.cache.lock().unwrap();
            cache
                .as_ref()
                .unwrap()
                .state
                .history
                .values()
                .filter(|r| r.root.body.is_some())
                .count()
        };
        for n in 1..=64 {
            let (mut changes, receipt) = update(n);
            changes.patches.push(PatchOp::PutAudit {
                key: format!("delivery/{n}"),
                value: Value::Int(n.into()),
            });
            db.commit("main", Revision(u64::from(n - 1)), changes, receipt)?;
        }
        assert_eq!(count(&db), 2);
        drop(db);
        let db = open(&uri);
        assert_eq!(count(&db), 2);
        let pinned = db.open_snapshot("main", Some(Revision(23)))?;
        for n in 1..=64 {
            let snapshot = db.open_snapshot("main", Some(Revision(n)))?;
            assert_eq!(
                snapshot.read_audit(&format!("delivery/{n}"))?,
                Some(Value::Int(n as i64))
            );
        }
        db.manage(ManageCommand::CreateBranch {
            name: "side".into(),
            from_branch: "main".into(),
            at: Some(Revision(23)),
        })?;
        db.manage(ManageCommand::Undo {
            branch: "side".into(),
            expected_rev: Revision(65),
        })?;
        assert_eq!(
            db.open_snapshot("side", None)?.read_audit("delivery/23")?,
            None
        );
        assert_eq!(count(&db), 2);
        assert_eq!(pinned.read_audit("delivery/23")?, Some(Value::Int(23)));
        assert_eq!(pinned.read_audit("delivery/24")?, None);
        // A row replaced behind an open handle must not be trusted just
        // because it passed the original scan. The undo link isn't hashed.
        db.0.db.transaction(true, |kv| {
            let k = key(b'r', &23u64.to_be_bytes());
            let (root, hash, _): (Root, Hash32, Option<Revision>) = decode(&kv.get(&k)?.unwrap())?;
            kv.put(&k, &encode(&(root, hash, Some(Revision(2))))?)
        })?;
        let err = db.open_snapshot("main", Some(Revision(23))).err().unwrap();
        assert_eq!(err.code, ErrorCode::StorageCorrupt);
    }
    Ok(())
}

#[test]
fn cold_read_budget_is_shared_by_clones_and_isolated_between_opens() {
    for scheme in [
        #[cfg(feature = "sqlite")]
        "sqlite",
        #[cfg(feature = "blobdb")]
        "blobdb",
    ] {
        let tmp = tempfile::tempdir().unwrap();
        let uri = format!("{scheme}:{}/db", tmp.path().display());
        let reopen = |bytes| {
            PersistentBackend::open_with_read_cache(
                &uri,
                &CompiledPackSet::default(),
                vec![],
                bytes,
            )
            .unwrap()
        };
        let scope = ScopeId("s".into());
        let id = NodeId("x".into());
        let db = reopen(0);
        for n in 1..=2 {
            let (changes, receipt) = update(n);
            db.commit("main", Revision(u64::from(n - 1)), changes, receipt)
                .unwrap();
        }
        drop(db);
        for budget in [0, 1 << 20] {
            let db = reopen(budget);
            let shared = db.clone();
            assert_eq!(db.read_cache_stats().unwrap().entries, 0);
            let past = db.open_snapshot("main", Some(Revision(1))).unwrap();
            let head = shared.open_snapshot("main", None).unwrap();
            let read = |s: &dyn Snapshot| s.read_node_arc(&scope, &id).unwrap().unwrap();
            let old = read(&*past);
            let new = read(&*head);
            assert_eq!(old.components[&CompTypeId(1)], Value::Int(1));
            assert_eq!(new.components[&CompTypeId(1)], Value::Int(2));
            let before = shared.read_cache_stats().unwrap();
            assert!(before.loads > 0);
            assert_eq!(before.budget_bytes, budget);
            assert_eq!(read(&*past), old);
            assert_eq!(read(&*head), new);
            let after = db.read_cache_stats().unwrap();
            assert_eq!(after, shared.read_cache_stats().unwrap());
            assert!(after.estimated_bytes <= budget);
            if budget == 0 {
                assert_eq!((after.entries, after.hits), (0, 0));
                assert_eq!(after.bypasses, after.loads);
                assert!(after.loads > before.loads);
            } else {
                assert!(after.entries > 0 && after.hits > before.hits);
                assert_eq!(after.loads, before.loads);
            }
        }
    }
}

#[cfg(feature = "sqlite")]
#[test]
fn unknown_or_mixed_storage_versions_are_never_initialized() {
    for version in [migration::CONFIG_V2, b"config/4"] {
        let tmp = tempfile::tempdir().unwrap();
        let uri = format!("sqlite:{}/db", tmp.path().display());
        let db = open(&uri);
        db.0.db
            .transaction(true, |kv| kv.put(version, b"unknown"))
            .unwrap();
        drop(db);
        let err = PersistentBackend::open(&uri, &CompiledPackSet::default(), vec![])
            .err()
            .unwrap();
        assert_eq!(err.code, ErrorCode::VersionConflict);
    }
}

fn edge(id: usize, src: &NodeId, dst: &NodeId) -> PatchOp {
    PatchOp::PutEdge {
        scope: ScopeId("s".into()),
        edge: Edge {
            id: EdgeId(format!("edge-{id:06}")),
            src: src.clone(),
            dst: dst.clone(),
            generation: Generation(1),
            components: [(CompTypeId(133), Value::Int(1))].into(),
        },
    }
}

fn read_paths(scheme: &str, n: usize) -> u64 {
    let tmp = tempfile::tempdir().unwrap();
    let uri = format!("{scheme}:{}/db", tmp.path().display());
    let scope = ScopeId("s".into());
    let x = NodeId("x".into());
    let upsert = |id: &NodeId, name: &str, field: &str, value: Value| OutboxEntry {
        outbox_seq: 0,
        revision: Revision(0),
        scope: scope.clone(),
        kind: "index_upsert".into(),
        entity: Some(EntityRef::Persistent {
            scope: scope.clone(),
            id: EntityId::Node(id.clone()),
        }),
        payload: Value::Map(
            [
                ("index".into(), Value::Str(name.into())),
                (field.into(), value),
            ]
            .into(),
        ),
    };
    let mut expected = Vec::new();
    let (mut c, r) = update(1);
    for i in 0..n {
        let id = NodeId(i.to_string());
        c.patches.push(PatchOp::PutNode {
            scope: scope.clone(),
            node: Node {
                id: id.clone(),
                generation: Generation(1),
                components: Default::default(),
            },
        });
        c.patches.push(edge(i, if i < 3 { &x } else { &id }, &id));
        if i < 100 {
            c.outbox.push(upsert(
                &id,
                "ordered",
                "key",
                Value::List(vec![Value::Int(i as i64)]),
            ));
            let text = format!("document {i}");
            let row = upsert(&id, "fulltext", "document", Value::Str(text.clone()));
            expected.push((row.entity.clone().unwrap(), text));
            c.outbox.push(row);
            c.patches.push(PatchOp::AppendInbox {
                scope: scope.clone(),
                delivery: crate::DeliveryRecord {
                    delivery_id: i.to_string(),
                    target_scope: scope.clone(),
                    channel: "c".into(),
                    at_rev: Revision(0),
                    at_seq: crate::Seq(i as u32),
                    payload: Value::Null,
                    provenance_occ_id: "o".into(),
                },
            });
        }
    }
    expected.sort_unstable();
    open(&uri).commit("main", Revision(0), c, r).unwrap();
    let db = open(&uri);
    let s = db.open_snapshot("main", None).unwrap();
    let start = graph_metrics().0;
    let scan = || {
        s.scan_adj(&scope, &x, Direction::Outgoing, None, 0)
            .unwrap()
    };
    let (rows, more) = scan();
    let reads = graph_metrics().0 - start;
    assert_eq!((rows.len(), more), (3, false));
    assert!((5..=8).contains(&reads), "{n} nodes, {reads} reads");
    let paths = || {
        assert_eq!(scan().0, rows);
        assert_eq!(
            s.read_ordered_entries(&scope, "ordered", &[Value::Int(70)])
                .unwrap()
                .len(),
            1
        );
        assert_eq!(
            s.read_search_documents(&scope, "fulltext").unwrap(),
            expected
        );
        assert_eq!(s.read_inbox(&scope, 97, 1).unwrap()[0].delivery_id, "97");
        (
            s.read_node_arc(&scope, &x).unwrap().unwrap(),
            s.read_edge_arc(&scope, &rows[0].edge_id).unwrap().unwrap(),
        )
    };
    let (node, edge) = paths();
    assert!(graph_metrics().0 - start < 24);
    let tx = TRANSACTIONS.get();
    let (again_node, again_edge) = paths();
    assert_eq!(TRANSACTIONS.get(), tx, "cache hit started a transaction");
    assert!(Arc::ptr_eq(&node, &again_node) && Arc::ptr_eq(&edge, &again_edge));
    let start = graph_metrics().0;
    let (changes, r) = update(2);
    db.commit("main", Revision(1), changes, r).unwrap();
    assert!(
        graph_metrics().0 - start <= 5,
        "single node update loaded siblings"
    );
    let start = graph_metrics().0;
    let (mut changes, r) = update(3);
    changes.patches = vec![PatchOp::SetComponent {
        scope: scope.clone(),
        entity: EntityId::Edge(rows[0].edge_id.clone()),
        comp: CompTypeId(133),
        value: Value::Int(3),
    }];
    db.commit("main", Revision(2), changes, r).unwrap();
    assert!(
        graph_metrics().0 - start <= 5,
        "field update loaded adjacency"
    );
    let (mut changes, r) = update(4);
    changes.patches = vec![PatchOp::DeleteEdge {
        scope: scope.clone(),
        id: rows[1].edge_id.clone(),
    }];
    let start = graph_metrics().0;
    db.commit("main", Revision(3), changes, r).unwrap();
    assert!(
        graph_metrics().0 - start <= 20,
        "deletion loaded unrelated graph data"
    );
    let current = db.open_snapshot("main", None).unwrap();
    assert_eq!(
        current
            .scan_adj(&scope, &x, Direction::Outgoing, None, 0)
            .unwrap()
            .0,
        [rows[0].clone(), rows[2].clone()]
    );
    assert_eq!(scan().0, rows);
    assert_eq!(
        current.read_inbox(&scope, 98, 1).unwrap()[0].delivery_id,
        "98"
    );
    assert_eq!(
        current.read_search_documents(&scope, "fulltext").unwrap(),
        expected
    );
    // At 5,000 edges the shard containing edge-000000 has exactly 65
    // members. Removing it must also fetch the sibling leaves for collapse.
    let (mut changes, r) = update(5);
    changes.patches = vec![PatchOp::DeleteEdge {
        scope: scope.clone(),
        id: rows[0].edge_id.clone(),
    }];
    let start = graph_metrics().0;
    db.commit("main", Revision(4), changes, r).unwrap();
    assert!(graph_metrics().0 - start <= 20 + 64);
    let after = db.open_snapshot("main", None).unwrap();
    assert_eq!(
        after
            .scan_adj(&scope, &x, Direction::Outgoing, None, 0)
            .unwrap()
            .0,
        rows[2..]
    );
    assert!(after.read_edge(&scope, &rows[0].edge_id).unwrap().is_none());

    // The writer has not loaded this index yet. Replacing a document needs
    // at most the scope, the index directory and one document page.
    let (mut changes, r) = update(6);
    changes.patches.clear();
    changes.outbox = vec![upsert(
        &NodeId("0".into()),
        "fulltext",
        "document",
        Value::Str("replaced".into()),
    )];
    let start = graph_metrics().0;
    db.commit("main", Revision(5), changes, r).unwrap();
    assert!(graph_metrics().0 - start <= 3);
    assert_eq!(
        s.read_search_documents(&scope, "fulltext").unwrap(),
        expected
    );
    expected[0].1 = "replaced".into();
    assert_eq!(
        db.open_snapshot("main", None)
            .unwrap()
            .read_search_documents(&scope, "fulltext")
            .unwrap(),
        expected
    );
    reads
}

#[test]
fn cold_read_cost_tracks_route_depth_and_hot_reads_skip_transactions() {
    for (scheme, enabled) in [
        ("sqlite", cfg!(feature = "sqlite")),
        ("blobdb", cfg!(feature = "blobdb")),
    ] {
        if enabled {
            let small = read_paths(scheme, 100);
            assert!(read_paths(scheme, 5_000) <= small + 2);
        }
    }
}

#[test]
fn changing_a_hamt_neighbor_does_not_rewrite_the_hub_directory() {
    let tmp = tempfile::tempdir().unwrap();
    let scheme = if cfg!(feature = "sqlite") {
        "sqlite"
    } else {
        "blobdb"
    };
    let uri = format!("{scheme}:{}/db", tmp.path().display());
    let hub = NodeId("x".into());
    let other = (0..)
        .map(|i| NodeId(i.to_string()))
        .find(|id| id.digest().0[0] & 63 == hub.digest().0[0] & 63)
        .unwrap();
    let scope = ScopeId("s".into());
    let (mut changes, r) = update(1);
    changes.patches.push(PatchOp::PutNode {
        scope: scope.clone(),
        node: Node {
            id: other.clone(),
            generation: Generation(1),
            components: Default::default(),
        },
    });
    changes
        .patches
        .extend((0..5000).map(|i| edge(i, &hub, &hub)));
    changes.patches.push(edge(5000, &other, &other));
    open(&uri).commit("main", Revision(0), changes, r).unwrap();
    let db = open(&uri);
    let s = db.open_snapshot("main", None).unwrap();
    let reads = graph_metrics().0;
    let (page, more) = s
        .scan_adj(&scope, &hub, Direction::Outgoing, None, 77)
        .unwrap();
    assert_eq!(page[0].edge_id.0, "edge-004928");
    assert!(more && graph_metrics().0 - reads <= 8);
    let before = db.block_count().unwrap();
    let bytes = graph_metrics().3;
    let (mut changes, r) = update(2);
    changes.patches = vec![edge(5001, &other, &other)];
    db.commit("main", Revision(1), changes, r).unwrap();
    assert!(db.block_count().unwrap() - before <= 12);
    assert!(graph_metrics().3 - bytes < 12_000);
    assert_eq!(
        s.scan_adj(&scope, &other, Direction::Both, None, 0)
            .unwrap()
            .0
            .len(),
        1
    );
    assert_eq!(
        db.open_snapshot("main", None)
            .unwrap()
            .scan_adj(&scope, &other, Direction::Both, None, 0)
            .unwrap()
            .0
            .len(),
        2
    );
}
