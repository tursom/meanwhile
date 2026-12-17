use super::*;

fn head(db: &dyn WorldStore, branch: &str) -> Revision {
    db.open_snapshot(branch, None).unwrap().revision()
}
fn fork(name: &str, src: &str, at: Revision) -> meanwhile_store::ManageCommand {
    CreateBranch {
        name: name.into(),
        from_branch: src.into(),
        at: Some(at),
    }
}
fn undo(name: &str, rev: Revision) -> meanwhile_store::ManageCommand {
    Undo {
        branch: name.into(),
        expected_rev: rev,
    }
}
fn write(db: &dyn WorldStore, branch: &str, id: &str, n: i64) -> Revision {
    let mut batch = changes(vec![put("x", n)]);
    batch.outbox.push(notify());
    db.commit(branch, head(db, branch), batch, receipt(id))
        .unwrap()
}
fn val(db: &dyn WorldStore, branch: &str) -> Option<Value> {
    db.open_snapshot(branch, None)
        .unwrap()
        .read_node(&scope(), &nid("x"))
        .unwrap()
        .map(|n| n.components[&CompTypeId(0)].clone())
}

#[test]
fn arbitrary_forks_and_successive_undos_never_reuse_revisions() {
    let db = store();
    let one = write(&db, "main", "one", 1);
    let two = write(&db, "main", "two", 2);
    db.manage(fork("side", "main", one)).unwrap();
    let side = head(&db, "side");
    assert!(side > two);
    assert_eq!(val(&db, "side"), Some(Value::Int(1)));
    let three = write(&db, "side", "three", 3);
    assert!(three > side);
    assert_eq!(val(&db, "main"), Some(Value::Int(2)));
    db.manage(undo("main", two)).unwrap();
    let back = head(&db, "main");
    assert!(back > three);
    assert_eq!(val(&db, "main"), Some(Value::Int(1)));
    for stale in [one, two, side, three] {
        assert_eq!(
            db.commit("main", stale, changes(vec![]), receipt("stale"))
                .unwrap_err()
                .code,
            ErrorCode::VersionConflict
        );
        assert_eq!(
            db.manage(undo("main", stale)).unwrap_err().code,
            ErrorCode::VersionConflict
        );
    }
    db.manage(undo("main", back)).unwrap();
    let empty = head(&db, "main");
    assert!(empty > back);
    assert_eq!(val(&db, "main"), None);
    assert_eq!(
        db.manage(undo("main", empty)).unwrap_err().code,
        ErrorCode::NotFound
    );
    // Undone revisions remain addressable. A nested fork can also select an ancestor.
    db.manage(fork("old", "main", two)).unwrap();
    assert_eq!(val(&db, "old"), Some(Value::Int(2)));
    db.manage(fork("nested", "side", one)).unwrap();
    assert_eq!(val(&db, "nested"), Some(Value::Int(1)));
    db.manage(fork("initial", "side", Revision(0))).unwrap();
    let initial = head(&db, "initial");
    assert!(initial > empty);
    let four = write(&db, "side", "four", 4);
    assert!(four > initial);
    assert_eq!(db.get_receipt("four").unwrap().unwrap().revision, four);
    assert_eq!(
        db.outbox()
            .iter()
            .map(|e| (e.outbox_seq, e.revision))
            .collect::<Vec<_>>(),
        vec![(1, one), (2, two), (3, three), (4, four)]
    );
    assert_eq!(db.read_outbox(2, 1).unwrap(), db.outbox()[2..3]);
    assert!(db.read_outbox(u64::MAX, 1).unwrap().is_empty());
    assert!(matches!(db.open_snapshot("main",Some(three)),Err(e) if e.code==ErrorCode::NotFound));
}

#[test]
fn tags_switch_and_timeline_cursor_follow_branch_ancestry() {
    let db = store();
    let one = commit(&db, vec![put("x", 1)]);
    commit(&db, vec![put("x", 2)]);
    db.manage(fork("a:b", "main", one)).unwrap();
    assert_eq!(
        db.manage(fork("a:b", "main", one)).unwrap_err().code,
        ErrorCode::VersionConflict
    );
    db.manage(SwitchBranch { name: "a:b".into() }).unwrap();
    let tag = Tag {
        name: "v1".into(),
        branch: "a:b".into(),
        at: Some(one),
    };
    db.manage(tag.clone()).unwrap();
    assert_eq!(db.manage(tag).unwrap_err().code, ErrorCode::VersionConflict);
    let list = db.manage(ListBranches).unwrap();
    assert_eq!(field(&list, "active"), &Value::Str("a:b".into()));
    assert_eq!(field(field(&list, "tags"), "v1"), &Value::Int(1));
    assert_eq!(field(field(&list, "branches"), "main"), &Value::Int(2));
    let timeline = |branch: &str, cursor, limit| Timeline {
        branch: branch.into(),
        cursor,
        limit,
    };
    let first = db.manage(timeline("a:b", None, 1)).unwrap();
    let Value::List(items) = field(&first, "entries") else {
        panic!()
    };
    assert_eq!(field(&items[0], "revision"), &Value::Int(3));
    assert_eq!(field(&items[0], "parent_rev"), &Value::Int(1));
    let Value::Str(cursor) = field(&first, "next_cursor") else {
        panic!()
    };
    write(&db, "a:b", "later", 4);
    let next = db.manage(timeline("a:b", Some(cursor.clone()), 4)).unwrap();
    let Value::List(items) = field(&next, "entries") else {
        panic!()
    };
    assert_eq!(items.len(), 2);
    assert_eq!(field(&items[1], "revision"), &Value::Int(0));
    assert_eq!(field(&next, "next_cursor"), &Value::Null);
    assert_eq!(
        db.manage(timeline("main", Some(cursor.clone()), 2))
            .unwrap_err()
            .code,
        ErrorCode::InvalidContinuation
    );
    assert_eq!(
        db.manage(timeline("main", Some("garbage".into()), 2))
            .unwrap_err()
            .code,
        ErrorCode::InvalidContinuation
    );
    assert_eq!(
        db.manage(fork("z", "main", Revision(50))).unwrap_err().code,
        ErrorCode::NotFound
    );
    assert_eq!(
        db.manage(SwitchBranch { name: "z".into() })
            .unwrap_err()
            .code,
        ErrorCode::NotFound
    );
}

#[test]
fn diff_only_reads_authorized_scope_roots() {
    let db = store();
    let a = commit(&db, vec![put("x", 1)]);
    let hash = snapshot(&db).scope_root_hash(&scope()).unwrap();
    let mut other = put("x", 2);
    if let PatchOp::PutNode { scope, .. } = &mut other {
        *scope = ScopeId("secret".into());
    }
    let b = commit(
        &db,
        vec![
            other,
            PatchOp::PutAudit {
                key: "private".into(),
                value: Value::Int(2),
            },
        ],
    );
    assert_eq!(hash, snapshot(&db).scope_root_hash(&scope()).unwrap());
    let diff = |from| Diff {
        from,
        to: b,
        authorized_scopes: BTreeSet::from([scope(), ScopeId("missing".into())]),
    };
    assert_eq!(
        field(&db.manage(diff(a)).unwrap(), "scopes"),
        &Value::Map(BTreeMap::new())
    );
    let changed = db.manage(diff(Revision(0))).unwrap();
    let Value::Map(changed) = field(&changed, "scopes") else {
        panic!()
    };
    assert_eq!(changed.keys().collect::<Vec<_>>(), vec!["a"]);
    assert_eq!(field(&changed["a"], "from"), &Value::Null);
    assert!(matches!(field(&changed["a"],"to"),Value::Str(s) if s.len()==64));
}

#[test]
fn copy_interns_only_the_selected_history_and_reuses_its_blocks() {
    let db = store();
    write(&db, "main", "one", 1);
    let two = write(&db, "main", "two", 2);
    let selected = db.block_count();
    db.manage(fork("side", "main", two)).unwrap();
    write(&db, "side", "sibling", 3);
    write(&db, "main", "later", 4);
    db.manage(Copy {
        target_uri: "memory:history".into(),
        branch: "main".into(),
        at: Some(two),
    })
    .unwrap();
    let copy = db.open_copy("memory:history").unwrap();
    drop(db);
    assert_eq!(copy.block_count(), selected);
    let pinned = snapshot(&copy);
    write(&copy, "main", "revert", 1);
    assert_eq!(copy.block_count(), selected + 1, "only the revision is new");
    assert_eq!(val(&copy, "main"), Some(Value::Int(1)));
    assert_eq!(
        pinned
            .read_node(&scope(), &nid("x"))
            .unwrap()
            .unwrap()
            .components[&CompTypeId(0)],
        Value::Int(2)
    );
}

#[test]
fn copy_opens_an_independent_store_at_the_requested_position() {
    let db = store();
    let one = write(&db, "main", "one", 1);
    db.manage(fork("side", "main", one)).unwrap();
    write(&db, "main", "other", 2);
    let side = write(&db, "side", "side", 3);
    write(&db, "side", "newer", 4);
    let copy = Copy {
        target_uri: "memory:dest".into(),
        branch: "side".into(),
        at: Some(side),
    };
    db.manage(copy.clone()).unwrap();
    assert_eq!(
        db.manage(copy).unwrap_err().code,
        ErrorCode::VersionConflict
    );
    let dest = db.open_copy("memory:dest").unwrap();
    assert_eq!(head(&dest, "main"), side);
    assert_eq!(val(&dest, "main"), Some(Value::Int(3)));
    assert_eq!(
        dest.get_receipt("one").unwrap(),
        db.get_receipt("one").unwrap()
    );
    for excluded in ["newer", "other"] {
        assert!(dest.get_receipt(excluded).unwrap().is_none());
    }
    assert_eq!(
        dest.outbox()
            .iter()
            .map(|e| e.outbox_seq)
            .collect::<Vec<_>>(),
        vec![1, 3]
    );
    write(&dest, "main", "different", 9);
    assert_eq!(dest.outbox().last().unwrap().outbox_seq, 4);
    assert_eq!(
        val(&db.open_copy("memory:dest").unwrap(), "main"),
        Some(Value::Int(9))
    );
    assert_eq!(val(&db, "side"), Some(Value::Int(4)));
    assert_eq!(val(&db, "main"), Some(Value::Int(2)));
    drop(db);
    assert_eq!(
        dest.open_snapshot("main", Some(one)).unwrap().revision(),
        one
    );
}
