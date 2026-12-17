use super::*;

fn graph() -> Backend {
    let mut packs = CompiledPackSet::default();
    for id in [0, 1, 2, 3, 4, 5, 130] {
        packs.comp_schemas.insert(
            CompTypeId(id),
            CompiledCompSchema {
                target: if id == 0 {
                    TargetKind::Node
                } else {
                    TargetKind::Edge
                },
                ephemeral: id == 4,
                edge_index: matches!(id, 1 | 3 | 130),
                role: ComponentRole::Primary,
                fields: BTreeMap::new(),
                requires: if id == 5 { vec![CompTypeId(1)] } else { vec![] },
            },
        );
    }
    Backend::new(&packs, vec![])
}
fn edge(id: &str, src: &str, dst: &str, components: &[u32]) -> PatchOp {
    PatchOp::PutEdge {
        scope: scope(),
        edge: Edge {
            id: EdgeId(id.into()),
            src: nid(src),
            dst: nid(dst),
            generation: Generation(42),
            components: components
                .iter()
                .map(|c| (CompTypeId(*c), Value::Int(9)))
                .collect(),
        },
    }
}
fn scan(
    s: &dyn Snapshot,
    node: &str,
    dir: Direction,
    comp: Option<u32>,
) -> Vec<meanwhile_store::AdjEntry> {
    let mut all = Vec::new();
    for page in 0..100 {
        let (entries, more) = s
            .scan_adj(&scope(), &nid(node), dir, comp.map(CompTypeId), page)
            .unwrap();
        if more {
            assert_eq!(entries.len(), 64);
        }
        all.extend(entries);
        if !more {
            return all;
        }
    }
    panic!("unterminated scan")
}

#[test]
fn paginated_multigraph_merges_buckets_and_self_loops_once() {
    let db = graph();
    let mut batch = vec![
        put("a", 1),
        put("b", 2),
        edge("self", "a", "a", &[1, 2, 3, 130]),
    ];
    for i in (0..193).rev() {
        batch.push(edge(&format!("e{i:03}"), "a", "b", &[1, 2, 3]));
    }
    commit(&db, batch);
    let s = snapshot(&db);
    let rows = scan(&*s, "a", Direction::Both, None);
    assert_eq!(rows.len(), 194);
    assert!(rows.windows(2).all(|p| p[0].edge_id < p[1].edge_id));
    assert_eq!(rows, scan(&*s, "a", Direction::Outgoing, Some(1)));
    assert_eq!(rows, scan(&*s, "a", Direction::Both, Some(3)));
    assert!(scan(&*s, "a", Direction::Both, Some(2)).is_empty());
    assert_eq!(scan(&*s, "a", Direction::Incoming, Some(130)), rows[193..]);
    assert_eq!(rows[0].peer, nid("b"));
    assert_eq!(rows[0].generation, Generation(42));
    assert!(rows[0].comp_bitset.contains(CompTypeId(2)));
    let incoming = scan(&*s, "b", Direction::Incoming, None);
    assert_eq!(incoming.len(), 193);
    assert!(incoming.iter().all(|r| r.peer == nid("a")));
    assert_eq!(
        s.scan_adj(&scope(), &nid("a"), Direction::Both, None, u32::MAX)
            .unwrap(),
        (vec![], false)
    );
    commit(&db, vec![edge("unindexed", "a", "b", &[2])]);
    let mixed = snapshot(&db);
    assert!(scan(&*mixed, "a", Direction::Both, Some(2)).is_empty());
    assert_eq!(scan(&*mixed, "a", Direction::Both, Some(1)), rows);
    let all = scan(&*mixed, "a", Direction::Both, None);
    assert_eq!(all[..194], rows);
    assert_eq!(all[194].edge_id, EdgeId("unindexed".into()));
    assert_eq!(
        scan(&*mixed, "b", Direction::Incoming, None)[193].peer,
        nid("a")
    );
    commit(
        &db,
        vec![PatchOp::DeleteEdge {
            scope: scope(),
            id: EdgeId("unindexed".into()),
        }],
    );
    assert_eq!(scan(&*snapshot(&db), "a", Direction::Both, None), rows);
    assert_eq!(
        mixed
            .read_edge(&scope(), &EdgeId("unindexed".into()))
            .unwrap()
            .unwrap()
            .generation,
        Generation(42)
    );
}

#[test]
fn edge_retarget_component_changes_and_delete_refresh_both_directions() {
    let db = graph();
    let id = EdgeId("e".into());
    commit(
        &db,
        vec![put("a", 1), put("b", 2), edge("e", "a", "b", &[1, 2])],
    );
    let old = snapshot(&db);
    let remove = |comp| PatchOp::RemoveComponent {
        scope: scope(),
        entity: EntityId::Edge(id.clone()),
        comp: CompTypeId(comp),
    };
    commit(
        &db,
        vec![
            PatchOp::SetComponent {
                scope: scope(),
                entity: EntityId::Edge(id.clone()),
                comp: CompTypeId(3),
                value: Value::Int(5),
            },
            remove(1),
        ],
    );
    let new = snapshot(&db);
    assert!(scan(&*new, "a", Direction::Both, Some(1)).is_empty());
    let rows = scan(&*new, "b", Direction::Incoming, Some(3));
    assert_eq!(rows.len(), 1);
    assert!(!rows[0].comp_bitset.contains(CompTypeId(1)));
    assert!(rows[0].comp_bitset.contains(CompTypeId(2)));
    commit(&db, vec![edge("e", "b", "a", &[1])]);
    assert!(scan(&*snapshot(&db), "a", Direction::Outgoing, None).is_empty());
    assert!(scan(&*snapshot(&db), "b", Direction::Incoming, None).is_empty());
    assert_eq!(
        scan(&*snapshot(&db), "a", Direction::Incoming, Some(1)).len(),
        1
    );
    assert_eq!(
        db.commit(
            "main",
            Revision(3),
            changes(vec![remove(1)]),
            receipt("bare")
        )
        .unwrap_err()
        .code,
        ErrorCode::SchemaInvalid
    );
    commit(
        &db,
        vec![PatchOp::DeleteEdge {
            scope: scope(),
            id: id.clone(),
        }],
    );
    for node in ["a", "b"] {
        assert!(scan(&*snapshot(&db), node, Direction::Both, None).is_empty());
    }
    assert!(snapshot(&db).read_edge(&scope(), &id).unwrap().is_none());
    assert_eq!(
        old.read_edge(&scope(), &id)
            .unwrap()
            .unwrap()
            .components
            .len(),
        2
    );
    assert_eq!(scan(&*old, "a", Direction::Outgoing, Some(1)).len(), 1);
    assert_eq!(
        new.read_edge(&scope(), &id).unwrap().unwrap().components[&CompTypeId(3)],
        Value::Int(5)
    );
}

#[test]
fn component_dependencies_use_the_final_edge_including_stored_components() {
    let db = graph();
    let id = EdgeId("e".into());
    let set = |comp| PatchOp::SetComponent {
        scope: scope(),
        entity: EntityId::Edge(id.clone()),
        comp: CompTypeId(comp),
        value: Value::Int(1),
    };
    let remove = |comp| PatchOp::RemoveComponent {
        scope: scope(),
        entity: EntityId::Edge(id.clone()),
        comp: CompTypeId(comp),
    };
    // Component 5 requires 1, including when first installed via PutEdge.
    commit(&db, vec![edge("e", "a", "b", &[2, 5]), set(1)]);
    commit(&db, vec![set(5)]);
    let pinned = snapshot(&db);
    let invalid = vec![remove(1), edge("other", "a", "b", &[1])];
    let err = db
        .commit(
            "main",
            pinned.revision(),
            changes(invalid),
            receipt("invalid"),
        )
        .unwrap_err();
    assert_eq!(err.code, ErrorCode::SchemaInvalid);
    assert_eq!(snapshot(&db).revision(), pinned.revision());
    assert!(db.get_receipt("invalid").unwrap().is_none());

    commit(&db, vec![remove(1), remove(5)]);
    assert_eq!(scan(&*pinned, "a", Direction::Outgoing, Some(1)).len(), 1);
    assert!(scan(&*snapshot(&db), "a", Direction::Outgoing, Some(1)).is_empty());
    commit(&db, vec![set(5), set(1)]);
    let rows = scan(&*snapshot(&db), "b", Direction::Incoming, Some(1));
    assert_eq!(rows.len(), 1);
    assert!(rows[0].comp_bitset.contains(CompTypeId(5)));
}

#[test]
fn component_dependencies_skip_deleted_edges_but_never_mask_invalid_patches() {
    let db = graph();
    let delete = || PatchOp::DeleteEdge {
        scope: scope(),
        id: EdgeId("e".into()),
    };
    let set = |comp| PatchOp::SetComponent {
        scope: scope(),
        entity: EntityId::Edge(EdgeId("e".into())),
        comp: CompTypeId(comp),
        value: Value::Int(1),
    };
    let rev = commit(&db, vec![edge("e", "a", "b", &[1])]);
    for (patches, code) in [
        (vec![delete(), set(1)], ErrorCode::NotFound),
        (vec![set(4), delete()], ErrorCode::EphemeralWriteForbidden),
        (vec![set(0), delete()], ErrorCode::SchemaInvalid),
        (
            vec![edge("e", "a", "b", &[]), set(1)],
            ErrorCode::SchemaInvalid,
        ),
    ] {
        let err = db
            .commit("main", rev, changes(patches), receipt("invalid"))
            .unwrap_err();
        assert_eq!(err.code, code);
        assert_eq!(snapshot(&db).revision(), rev);
    }
    commit(&db, vec![edge("e", "a", "b", &[5]), delete()]);
    assert!(scan(&*snapshot(&db), "a", Direction::Outgoing, None).is_empty());
}

#[test]
fn invalid_patches_abort_whole_batch_and_leave_request_reusable() {
    let db = graph();
    let count = db.block_count();
    let ephemeral_ref = Value::Ref(EntityRef::Ephemeral {
        overlay: OverlayId(0),
        id: EntityId::Node(nid("x")),
    });
    for (bad, code) in [
        (edge("e", "a", "b", &[]), ErrorCode::SchemaInvalid),
        (edge("e", "a", "b", &[0]), ErrorCode::SchemaInvalid),
        (edge("e", "a", "b", &[5]), ErrorCode::SchemaInvalid),
        (
            edge("e", "a", "b", &[4]),
            ErrorCode::EphemeralWriteForbidden,
        ),
        (
            PatchOp::PutAudit {
                key: "bad".into(),
                value: Value::List(vec![ephemeral_ref]),
            },
            ErrorCode::EphemeralWriteForbidden,
        ),
        (
            PatchOp::DeleteNode {
                scope: scope(),
                id: nid("missing"),
            },
            ErrorCode::NotFound,
        ),
        (
            PatchOp::DeleteEdge {
                scope: scope(),
                id: EdgeId("missing".into()),
            },
            ErrorCode::NotFound,
        ),
        (
            PatchOp::AppendInbox {
                scope: ScopeId("b".into()),
                delivery: delivery(1),
            },
            ErrorCode::SchemaInvalid,
        ),
    ] {
        let mut batch = changes(vec![put("a", 1), put("b", 2), bad]);
        batch.outbox.push(notify());
        assert_eq!(
            db.commit("main", Revision(0), batch, receipt("retry"))
                .unwrap_err()
                .code,
            code
        );
        assert_eq!(snapshot(&db).scope_root_hash(&scope()).unwrap(), None);
        assert_eq!(db.block_count(), count);
        assert!(db.outbox().is_empty());
        assert!(db.get_receipt("retry").unwrap().is_none());
    }
    db.commit(
        "main",
        Revision(0),
        changes(vec![put("a", 1)]),
        receipt("retry"),
    )
    .unwrap();
    commit(
        &db,
        vec![PatchOp::RemoveComponent {
            scope: scope(),
            entity: EntityId::Node(nid("a")),
            comp: CompTypeId(0),
        }],
    );
    assert!(snapshot(&db)
        .read_node(&scope(), &nid("a"))
        .unwrap()
        .unwrap()
        .components
        .is_empty());
}

fn delivery(seq: u32) -> DeliveryRecord {
    DeliveryRecord {
        delivery_id: seq.to_string(),
        target_scope: scope(),
        channel: "c".into(),
        at_rev: Revision(777),
        at_seq: Seq(seq),
        payload: Value::Int(seq.into()),
        provenance_occ_id: "o".into(),
    }
}

#[test]
fn interleaving_branches_stamp_delivery_receipt_and_outbox_with_actual_revision() {
    let db = store();
    db.manage(CreateBranch {
        name: "side".into(),
        from_branch: "main".into(),
        at: None,
    })
    .unwrap();
    let mut batch = changes(vec![PatchOp::AppendInbox {
        scope: scope(),
        delivery: delivery(7),
    }]);
    batch.outbox.push(notify());
    let mut original = receipt("jump");
    let rev = db
        .commit("main", Revision(0), batch, original.clone())
        .unwrap();
    assert!(rev > Revision(1));
    let mut expected = delivery(7);
    expected.at_rev = rev;
    assert_eq!(
        snapshot(&db).read_inbox(&scope(), 0, 1).unwrap(),
        vec![expected]
    );
    original.revision = rev;
    assert_eq!(db.get_receipt("jump").unwrap(), Some(original));
    assert_eq!(db.outbox()[0].revision, rev);
    assert!(db
        .open_snapshot("side", None)
        .unwrap()
        .read_inbox(&scope(), 0, 1)
        .unwrap()
        .is_empty());
}

#[test]
fn paged_inbox_translates_local_seq_and_audit_is_separate() {
    let db = store();
    let append = |seq| PatchOp::AppendInbox {
        scope: scope(),
        delivery: delivery(seq),
    };
    let first = commit(&db, (0..150).rev().map(append).collect());
    let pinned = snapshot(&db);
    let second = commit(&db, vec![append(0)]);
    let before = snapshot(&db);
    commit(
        &db,
        vec![PatchOp::PutAudit {
            key: "k".into(),
            value: Value::Int(7),
        }],
    );
    let after = snapshot(&db);
    assert_eq!(
        before.scope_root_hash(&scope()).unwrap(),
        after.scope_root_hash(&scope()).unwrap()
    );
    assert_eq!(before.read_audit("k").unwrap(), None);
    assert_eq!(after.read_audit("k").unwrap(), Some(Value::Int(7)));
    assert_ne!(
        pinned.scope_root_hash(&scope()).unwrap(),
        after.scope_root_hash(&scope()).unwrap()
    );
    let rows = after.read_inbox(&scope(), 30, 200).unwrap();
    assert_eq!(rows.len(), 121);
    for (i, row) in rows[..120].iter().enumerate() {
        assert_eq!((row.at_rev, row.at_seq), (first, Seq(30 + i as u32)));
    }
    assert_eq!((rows[120].at_rev, rows[120].at_seq), (second, Seq(0)));
    assert_eq!(after.read_inbox(&scope(), 149, 1).unwrap(), rows[119..120]);
    assert!(pinned.read_inbox(&scope(), 150, 1).unwrap().is_empty());
    assert!(after.read_inbox(&scope(), u64::MAX, 1).unwrap().is_empty());
    assert!(after.read_inbox(&scope(), 0, 0).unwrap().is_empty());
}
