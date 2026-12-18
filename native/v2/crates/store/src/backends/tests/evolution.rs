use super::*;
use crate::{Direction, Edge, EdgeId, EntityId, EntityRef};
use meanwhile_blueprint::{
    CompiledCompSchema, CompiledIndexSpec, CompiledSearchSpec, ComponentRole, FieldSchema,
    TargetKind,
};
use ManageCommand::*;

const ITEM: CompTypeId = CompTypeId(138);
const LINK: CompTypeId = CompTypeId(0);
const EXTRA: CompTypeId = CompTypeId(3);

struct Program {
    packs: CompiledPackSet,
    lock: BlueprintLock,
}

impl Program {
    fn new(v: u8) -> Self {
        let mut packs = CompiledPackSet::default();
        let mut docs = vec![];
        let mut roots = vec![];
        if v > 0 {
            let schema = |target, edge_index| CompiledCompSchema {
                target,
                edge_index,
                ephemeral: false,
                role: ComponentRole::Primary,
                fields: BTreeMap::new(),
                requires: vec![],
            };
            packs.pack_order.push(("test".into(), v.into()));
            packs.pack_digest = Hash32([v; 32]);
            packs.comp_by_name = [("test.Item".into(), ITEM), ("test.Link".into(), LINK)].into();
            let mut item = schema(TargetKind::Node, false);
            item.fields.insert(
                "n".into(),
                FieldSchema {
                    ty: "int".into(),
                    min: None,
                    max: None,
                    default: None,
                },
            );
            packs.comp_schemas = [(ITEM, item), (LINK, schema(TargetKind::Edge, false))].into();
            let extra = if v > 1 {
                packs
                    .comp_schemas
                    .insert(EXTRA, schema(TargetKind::Edge, true));
                packs.comp_by_name.insert("test.Extra".into(), EXTRA);
                r#", "Extra":{"target":"edge","edge_index":true}"#
            } else {
                ""
            };
            docs.push(format!(r#"{{"format":"meanwhile.blueprint/2","pack":{{"id":"test","version":{v}}},"components":{{"Item":{{"target":"node","fields":{{"n":{{"type":"int"}}}}}},"Link":{{"target":"edge"}}{extra}}}}}"#));
            roots.push("test".into());
            packs.indexes.insert(
                "sort".into(),
                CompiledIndexSpec {
                    target_component: ITEM,
                    filter_expr: None,
                    order_by: vec!["n".into()],
                },
            );
            packs.search_indexes.insert(
                "text".into(),
                CompiledSearchSpec {
                    target_component: ITEM,
                    fields: vec![],
                    analyzers: vec![],
                    scope_partitioned: true,
                },
            );
        }
        let lock = BlueprintLock {
            docs,
            roots,
            digest: packs.pack_digest,
            layout: packs.comp_by_name.clone(),
            inherited: v > 1,
        };
        Self { packs, lock }
    }
    fn open(&self, uri: &str) -> Result<PersistentBackend> {
        PersistentBackend::open_locked(uri, &self.packs, vec![], self.lock.clone())
    }
    fn change<'a>(&'a self, from: &Program, expected: u64, id: u8) -> BlueprintChange<'a> {
        BlueprintChange {
            branch: "main",
            expected: Revision(expected),
            source: from.lock.id(),
            packs: &self.packs,
            lock: self.lock.clone(),
            receipt: update(id).1,
            patches: vec![],
            rows: vec![],
            rebuild: false,
            preview: false,
            undo: false,
        }
    }
}

fn s() -> ScopeId {
    ScopeId("s".into())
}
fn x() -> NodeId {
    NodeId("x".into())
}
fn e() -> EdgeId {
    EdgeId("self".into())
}
fn item(n: i64) -> Value {
    Value::Map([("n".into(), Value::Int(n))].into())
}
fn rows(n: i64) -> Vec<OutboxEntry> {
    [
        ("sort", "key", Value::List(vec![Value::Int(n)])),
        ("text", "document", Value::Str(n.to_string())),
    ]
    .into_iter()
    .map(|(name, field, data)| OutboxEntry {
        revision: Revision(0),
        outbox_seq: 0,
        scope: s(),
        kind: "index_upsert".into(),
        entity: Some(EntityRef::Persistent {
            scope: s(),
            id: EntityId::Node(x()),
        }),
        payload: Value::Map(
            [
                ("index".into(), Value::Str(name.into())),
                (field.into(), data),
            ]
            .into(),
        ),
    })
    .collect()
}

fn seed(db: &dyn WorldStore) -> Result<()> {
    let node = |id, components| PatchOp::PutNode {
        scope: s(),
        node: Node {
            id,
            generation: Generation(4),
            components,
        },
    };
    let patches = vec![
        node(x(), [(ITEM, item(1))].into()),
        node(NodeId("isolated".into()), BTreeMap::new()),
        PatchOp::PutEdge {
            scope: s(),
            edge: Edge {
                id: e(),
                src: x(),
                dst: x(),
                generation: Generation(9),
                components: [(LINK, Value::Map(Default::default()))].into(),
            },
        },
        PatchOp::PutAudit {
            key: migration::RECEIPT_LOCK.into(),
            value: Value::Int(7),
        },
    ];
    db.commit(
        "main",
        Revision(0),
        ScopedChangeSet {
            patches,
            outbox: rows(1),
        },
        update(1).1,
    )?;
    Ok(())
}
fn upgrade<'a>(one: &Program, two: &'a Program) -> BlueprintChange<'a> {
    BlueprintChange {
        patches: vec![
            PatchOp::SetComponent {
                scope: s(),
                entity: EntityId::Node(x()),
                comp: ITEM,
                value: item(2),
            },
            PatchOp::SetComponent {
                scope: s(),
                entity: EntityId::Edge(e()),
                comp: EXTRA,
                value: Value::Map(Default::default()),
            },
        ],
        rebuild: true,
        rows: rows(2),
        ..two.change(one, 1, 2)
    }
}
fn check_graph(snap: &dyn Snapshot, program: &Program, n: i64) -> Result<()> {
    assert_eq!(snap.blueprint_lock(), Some(&program.lock));
    assert_eq!(snap.locked_packs()[0].2, program.lock.digest);
    let mut seen = vec![];
    snap.visit_entities(&mut |entity, components, generation| {
        let EntityRef::Persistent { scope, id } = entity else {
            panic!()
        };
        // Call into the same snapshot during a cold visit.
        assert_eq!(
            snap.read_audit(migration::RECEIPT_LOCK)?,
            Some(Value::Int(7))
        );
        assert_eq!(scope, &s());
        seen.push((id.clone(), generation, components.len()));
        Ok(())
    })?;
    assert_eq!(
        seen,
        [
            (EntityId::Node(NodeId("isolated".into())), 4, 0),
            (EntityId::Node(x()), 4, 1),
            (EntityId::Edge(e()), 9, n as usize)
        ]
    );
    assert_eq!(
        snap.read_node(&s(), &x())?.unwrap().components[&ITEM],
        item(n)
    );
    let hits = snap.read_ordered_entries(&s(), "sort", &[])?;
    assert_eq!(hits.len(), 1);
    assert_eq!(hits[0].sort_key, vec![Value::Int(n)]);
    assert_eq!(
        snap.read_search_documents(&s(), "text")?,
        vec![(hits[0].entity.clone(), n.to_string())]
    );
    for dir in [Direction::Outgoing, Direction::Incoming] {
        assert_eq!(
            snap.scan_adj(&s(), &x(), dir, Some(EXTRA), 0)?.0.len(),
            (n - 1) as usize
        );
    }
    Ok(())
}

fn exercise(db: &dyn WorldStore, one: &Program, two: &Program) -> Result<()> {
    let pinned = db.open_snapshot("main", None)?;
    let change = || upgrade(one, two);
    assert_eq!(
        db.evolve(BlueprintChange {
            preview: true,
            ..change()
        })?,
        Revision(1)
    );
    assert!(db.get_receipt("2")?.is_none());
    db.manage(CreateBranch {
        name: "fork".into(),
        from_branch: "main".into(),
        at: None,
    })?;
    assert_eq!(db.evolve(change())?, Revision(3));
    assert_eq!(db.evolve(change())?, Revision(3));
    assert_eq!(
        db.evolve(BlueprintChange {
            receipt: update(42).1,
            ..change()
        })
        .unwrap_err()
        .code,
        ErrorCode::VersionConflict
    );
    assert_eq!(
        db.commit(
            "main",
            Revision(3),
            ScopedChangeSet {
                patches: vec![],
                outbox: vec![]
            },
            update(2).1
        )
        .unwrap_err()
        .code,
        ErrorCode::IdempotencyConflict
    );
    check_graph(pinned.as_ref(), one, 1)?;
    check_graph(db.open_snapshot("fork", None)?.as_ref(), one, 1)?;
    check_graph(db.open_snapshot("main", None)?.as_ref(), two, 2)?;
    db.commit(
        "main",
        Revision(3),
        ScopedChangeSet {
            patches: vec![],
            outbox: vec![],
        },
        update(3).1,
    )?;
    let undo = |v| Undo {
        branch: "main".into(),
        expected_rev: Revision(v),
    };
    db.manage(undo(4))?;
    assert_eq!(db.undo_target("main", Revision(5))?, Revision(1));
    assert_eq!(
        db.manage(undo(5)).unwrap_err().message,
        "blueprint_approval_required"
    );
    let restore = || BlueprintChange {
        undo: true,
        patches: vec![PatchOp::DeleteNode {
            scope: s(),
            id: x(),
        }],
        ..one.change(two, 5, 4)
    };
    assert_eq!(
        db.evolve(BlueprintChange {
            preview: true,
            ..restore()
        })?,
        Revision(5)
    );
    assert_eq!(db.evolve(restore())?, Revision(6));
    assert_eq!(db.get_receipt("4")?.unwrap().revision, Revision(6));
    assert_eq!(db.undo_target("main", Revision(6))?, Revision(0));
    check_graph(db.open_snapshot("main", None)?.as_ref(), one, 1)?;
    Ok(())
}

#[test]
fn memory_evolution_and_guards() -> Result<()> {
    let (one, two) = (Program::new(1), Program::new(2));
    let db = MemoryBackend::new_locked(&one.packs, vec![], one.lock.clone())?;
    seed(&db)?;
    let count = db.block_count();
    let change = || upgrade(&one, &two);
    for preview in [false, true] {
        let bad = BlueprintChange {
            preview,
            patches: vec![PatchOp::DeleteNode {
                scope: s(),
                id: x(),
            }],
            ..change()
        };
        assert_eq!(db.evolve(bad).unwrap_err().code, ErrorCode::SchemaInvalid);
        let bad = BlueprintChange {
            preview,
            source: Hash32([0; 32]),
            ..change()
        };
        assert_eq!(db.evolve(bad).unwrap_err().code, ErrorCode::VersionConflict);
        let mut bad = change();
        bad.preview = preview;
        bad.rows[1].kind = "delivery_notify".into();
        assert_eq!(db.evolve(bad).unwrap_err().code, ErrorCode::SchemaInvalid);
    }
    let mut bad = two.packs.clone();
    bad.comp_schemas.get_mut(&LINK).unwrap().edge_index = true;
    assert!(db
        .evolve(BlueprintChange {
            packs: &bad,
            ..change()
        })
        .is_err());
    assert_eq!(db.block_count(), count);
    exercise(&db, &one, &two)?;
    assert_eq!(db.outbox().len(), 2);
    db.manage(Copy {
        target_uri: "memory:copy".into(),
        branch: "main".into(),
        at: Some(Revision(3)),
    })?;
    check_graph(
        db.open_copy("memory:copy")?
            .open_snapshot("main", None)?
            .as_ref(),
        &two,
        2,
    )
}

fn schemes() -> impl Iterator<Item = &'static str> {
    [
        #[cfg(feature = "sqlite")]
        "sqlite",
        #[cfg(feature = "blobdb")]
        "blobdb",
    ]
    .into_iter()
}

#[test]
fn cold_history_archive_and_ancestor_only_copy() -> Result<()> {
    let (one, two) = (Program::new(1), Program::new(2));
    for scheme in schemes() {
        let dir = tempfile::tempdir().unwrap();
        let uri = |name| format!("{scheme}:{}/{}", dir.path().display(), name);
        let path = uri("store");
        seed(&one.open(&path)?)?;
        assert!(PersistentBackend::open(&path, &one.packs, vec![]).is_err());
        assert!(two.open(&path).is_err());
        exercise(&one.open(&path)?, &one, &two)?;
        let db = one.open(&path)?;
        assert_eq!(db.read_outbox(0, 10)?.len(), 2);
        check_graph(
            db.open_snapshot("main", Some(Revision(3)))?.as_ref(),
            &two,
            2,
        )?;
        check_graph(db.open_snapshot("main", None)?.as_ref(), &one, 1)?;
        let copy = uri("copy");
        db.manage(Copy {
            target_uri: copy.clone(),
            branch: "fork".into(),
            at: None,
        })?;
        assert!(one.open(&copy)?.get_receipt("2")?.is_none());
        Db::open(&copy)?.transaction(false, |kv| {
            assert!(kv.get(&key(b'l', &two.lock.id().0))?.is_none());
            assert!(kv
                .get(&key(b'd', &crate::blueprint::doc_id(&two.lock.docs[0]).0))?
                .is_none());
            Ok(())
        })?;
        let archive_path = dir.path().join("archive").display().to_string();
        db.manage(Archive {
            archive_path: archive_path.clone(),
        })?;
        let other = schemes().find(|s| *s != scheme).unwrap_or(scheme);
        let restored = format!("{other}:{}/restore", dir.path().display());
        db.manage(Restore {
            archive_path,
            target_uri: restored.clone(),
        })?;
        let copy = one.open(&restored)?;
        assert_eq!(copy.get_receipt("4")?, db.get_receipt("4")?);
        check_graph(
            copy.open_snapshot("main", Some(Revision(3)))?.as_ref(),
            &two,
            2,
        )?;
        check_graph(copy.open_snapshot("fork", None)?.as_ref(), &one, 1)?;
        drop(db);
        // Damage only the undone document, which is not used by either head.
        let doc = crate::blueprint::doc_id(&two.lock.docs[0]);
        Db::open(&path)?.transaction(true, |kv| kv.put(&key(b'd', &doc.0), b"{}"))?;
        assert!(matches!(one.open(&path), Err(err) if err.code == ErrorCode::StorageCorrupt));
    }
    Ok(())
}

#[test]
fn conversion_preserves_input_catalog_receipts_indexes_and_undo() -> Result<()> {
    fn files(dir: &Path) -> BTreeMap<std::path::PathBuf, Hash32> {
        let mut result = BTreeMap::new();
        for entry in std::fs::read_dir(dir).unwrap() {
            let path = entry.unwrap().path();
            if path.is_dir() {
                result.extend(files(&path));
            } else {
                let bytes = std::fs::read(&path).unwrap();
                result.insert(path, bytes.digest());
            }
        }
        result
    }
    let one = Program::new(1);
    for scheme in schemes() {
        let dir = tempfile::tempdir().unwrap();
        let input = dir.path().join("input");
        std::fs::create_dir(&input).unwrap();
        let source = format!("{scheme}:{}/old", input.display());
        let dest = format!("{scheme}:{}/new", dir.path().display());
        let db = PersistentBackend::open(&source, &one.packs, vec![])?;
        assert!(one.open(&source).is_err());
        seed(&db)?;
        db.manage(CreateBranch {
            name: "side".into(),
            from_branch: "main".into(),
            at: None,
        })?;
        db.manage(SwitchBranch {
            name: "side".into(),
        })?;
        db.manage(Tag {
            name: "v1".into(),
            branch: "main".into(),
            at: None,
        })?;
        db.manage(Undo {
            branch: "main".into(),
            expected_rev: Revision(1),
        })?;
        let branches = db.manage(ListBranches)?;
        let receipt = db.get_receipt("1")?;
        let log = db.read_outbox(0, 100)?;
        drop(db);
        let original = files(&input);
        let convert = || migration::convert_copy(&source, &dest, &one.packs, &[], one.lock.clone());
        let report = convert()?;
        assert!(!report.needs_upgrade());
        assert_eq!(
            (
                report.format,
                report.revisions,
                report.receipts,
                report.outbox
            ),
            ("config/4", 4, 1, 2)
        );
        assert!(matches!(convert(), Err(err) if err.code == ErrorCode::VersionConflict));
        assert_eq!(files(&input), original);
        let new = one.open(&dest)?;
        assert_eq!(new.manage(ListBranches)?, branches);
        assert_eq!(new.get_receipt("1")?, receipt);
        assert_eq!(new.read_outbox(0, 100)?, log);
        check_graph(new.open_snapshot("side", None)?.as_ref(), &one, 1)?;
        assert!(PersistentBackend::open(&source, &one.packs, vec![])?
            .open_snapshot("main", None)?
            .blueprint_lock()
            .is_none());
    }
    Ok(())
}

#[test]
fn faults_and_quota_roll_back_every_object() -> Result<()> {
    let (one, two) = (Program::new(1), Program::new(2));
    for scheme in schemes() {
        let dir = tempfile::tempdir().unwrap();
        let path = format!("{scheme}:{}/db", dir.path().display());
        seed(&one.open(&path)?)?;
        let change = || upgrade(&one, &two);
        let db = one.open(&path)?;
        assert_eq!(
            db.with_write_limit(0).evolve(change()).unwrap_err().code,
            ErrorCode::BudgetExceeded
        );
        for after in *b"dlbrqh" {
            let err = db
                .transaction(true, |w, kv| w.evolve(&mut Fault { kv, after }, change()))
                .unwrap_err();
            assert_eq!(err.message, "injected failure");
            let other = one.open(&path)?;
            assert!(other.get_receipt("2")?.is_none());
            check_graph(other.open_snapshot("main", None)?.as_ref(), &one, 1)?;
            other.transaction(false, |_, kv| {
                assert!(kv.get(&key(b'l', &two.lock.id().0))?.is_none());
                assert!(kv
                    .get(&key(b'd', &crate::blueprint::doc_id(&two.lock.docs[0]).0))?
                    .is_none());
                Ok(())
            })?;
        }
        assert_eq!(db.evolve(change())?, Revision(2));
    }
    Ok(())
}

#[test]
fn rules_only_race_keeps_graph_pages_and_respects_a_pinned_baseline() -> Result<()> {
    let (empty, one) = (Program::new(0), Program::new(1));
    for scheme in schemes() {
        let dir = tempfile::tempdir().unwrap();
        let path = format!("{scheme}:{}/db", dir.path().display());
        let db = empty.open(&path)?;
        crate::initialize_graph(
            &db,
            vec![(
                s(),
                Node {
                    id: x(),
                    generation: Generation(31),
                    components: BTreeMap::new(),
                },
            )],
            vec![],
            vec![("pinned".into(), Value::Int(1))],
        )?;
        assert_eq!(
            db.undo_target("main", Revision(1)).unwrap_err().code,
            ErrorCode::NotFound
        );
        let count = db.block_count()?;
        let original = db.open_snapshot("main", None)?.scope_root_hash(&s())?;
        let writer = empty.open(&path)?;
        let race = |store: &PersistentBackend| store.evolve(one.change(&empty, 1, 2));
        std::thread::scope(|threads| {
            let first = threads.spawn(|| race(&writer));
            assert_eq!(race(&db).unwrap(), Revision(2));
            assert_eq!(first.join().unwrap().unwrap(), Revision(2));
        });
        assert_eq!(db.block_count()?, count + 1);
        assert_eq!(
            db.open_snapshot("main", None)?.scope_root_hash(&s())?,
            original
        );
        assert_eq!(
            writer.evolve(BlueprintChange {
                undo: true,
                ..empty.change(&one, 2, 3)
            })?,
            Revision(3)
        );
        assert_eq!(
            db.undo_target("main", Revision(3)).unwrap_err().code,
            ErrorCode::NotFound
        );
        assert_eq!(
            db.open_snapshot("main", None)?.blueprint_lock(),
            Some(&empty.lock)
        );
    }
    Ok(())
}
