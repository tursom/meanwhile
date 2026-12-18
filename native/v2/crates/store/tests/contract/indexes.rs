use super::*;
fn entity(name: &str) -> EntityRef {
    EntityRef::Persistent {
        scope: scope(),
        id: EntityId::Node(nid(name)),
    }
}
fn index(name: &str, id: &str, data: Option<(&str, Value)>) -> OutboxEntry {
    let mut fields = BTreeMap::from([("index".into(), Value::Str(name.into()))]);
    let kind = if let Some((key, value)) = data {
        fields.insert(key.into(), value);
        "index_upsert"
    } else {
        "index_tombstone"
    };
    OutboxEntry {
        kind: kind.into(),
        entity: Some(entity(id)),
        payload: Value::Map(fields),
        ..notify()
    }
}
fn key(id: &str, values: Vec<Value>) -> OutboxEntry {
    index("p.order", id, Some(("key", Value::List(values))))
}
fn document(id: &str, text: &str) -> OutboxEntry {
    index("p.text", id, Some(("document", Value::Str(text.into()))))
}
fn apply(db: &dyn WorldStore, entries: Vec<OutboxEntry>) -> Revision {
    let rev = snapshot(db).revision();
    db.commit(
        "main",
        rev,
        ScopedChangeSet {
            patches: vec![],
            outbox: entries,
        },
        receipt(&format!("index-{}", rev.0)),
    )
    .unwrap()
}

#[test]
fn ordered_ranges_span_pages_with_ties_and_full_prefixes() {
    let db = store();
    let mut expected = Vec::new();
    let mut updates = Vec::new();
    for i in (0..300).rev() {
        let name = format!("n{i}");
        let sort_key = vec![Value::Int(i % 3), Value::Int(i % 13 - 7)];
        updates.push(key(&name, sort_key.clone()));
        expected.push(IndexHit {
            entity: entity(&name),
            sort_key,
        });
    }
    expected.sort_by(|a, b| (&a.sort_key, &a.entity).cmp(&(&b.sort_key, &b.entity)));
    apply(&db, updates);
    let pinned = snapshot(&db);
    for prefix in [
        vec![],
        vec![Value::Int(1)],
        vec![Value::Int(2), Value::Int(-1)],
        vec![Value::Int(5)],
    ] {
        let hits = pinned
            .read_ordered_entries(&scope(), "p.order", &prefix)
            .unwrap();
        assert_eq!(
            hits,
            expected
                .iter()
                .filter(|r| r.sort_key.starts_with(&prefix))
                .cloned()
                .collect::<Vec<_>>()
        );
    }
    apply(
        &db,
        (0..300)
            .map(|i| index("p.order", &format!("n{i}"), None))
            .collect(),
    );
    assert!(snapshot(&db)
        .read_ordered_entries(&scope(), "p.order", &[])
        .unwrap()
        .is_empty());
    assert_eq!(
        pinned
            .read_ordered_entries(&scope(), "p.order", &[])
            .unwrap(),
        expected
    );
}

#[test]
fn upsert_replaces_only_same_entity_and_index_in_same_scope() {
    let db = store();
    let other = ScopeId("other".into());
    let mut separate = document("a", "other scope");
    let other_entity = EntityRef::Persistent {
        scope: other.clone(),
        id: EntityId::Node(nid("a")),
    };
    separate.scope = other.clone();
    separate.entity = Some(other_entity.clone());
    let edge = EntityRef::Persistent {
        scope: scope(),
        id: EntityId::Edge(EdgeId("a".into())),
    };
    let mut same_name = document("a", "edge");
    same_name.entity = Some(edge.clone());
    apply(
        &db,
        vec![
            document("a", "  First\n第二段  "),
            document("b", ""),
            key("a", vec![Value::Int(9)]),
            separate,
            same_name,
        ],
    );
    let pinned = snapshot(&db);
    let other_hash = pinned.scope_root_hash(&other).unwrap();
    apply(
        &db,
        vec![
            document("a", "intermediate"),
            document("a", "second second"),
            key("a", vec![Value::Bool(true)]),
        ],
    );
    let s = snapshot(&db);
    assert_eq!(s.scope_root_hash(&other).unwrap(), other_hash);
    assert_eq!(
        s.read_search_documents(&other, "p.text").unwrap(),
        vec![(other_entity, "other scope".to_owned())]
    );
    assert_eq!(
        s.read_search_documents(&scope(), "p.text").unwrap(),
        vec![
            (entity("a"), "second second".to_owned()),
            (entity("b"), String::new()),
            (edge.clone(), "edge".to_owned()),
        ]
    );
    assert_eq!(
        s.read_ordered_entries(&scope(), "p.order", &[]).unwrap(),
        vec![IndexHit {
            entity: entity("a"),
            sort_key: vec![Value::Bool(true)]
        }]
    );
    assert_eq!(
        pinned.read_search_documents(&scope(), "p.text").unwrap(),
        vec![
            (entity("a"), "  First\n第二段  ".to_owned()),
            (entity("b"), String::new()),
            (edge.clone(), "edge".to_owned()),
        ]
    );
    apply(
        &db,
        vec![index("p.text", "a", None), index("p.text", "a", None)],
    );
    let s = snapshot(&db);
    assert_eq!(
        s.read_search_documents(&scope(), "p.text").unwrap(),
        vec![(entity("b"), String::new()), (edge, "edge".to_owned())]
    );
    assert_eq!(
        s.read_ordered_entries(&scope(), "p.order", &[])
            .unwrap()
            .len(),
        1
    );
    assert_eq!(db.outbox().len(), 10);
}

#[test]
fn scope_hash_tracks_document_contents_and_last_tombstone() {
    let db = store();
    apply(&db, vec![key("a", vec![])]);
    let hash = || snapshot(&db).scope_root_hash(&scope()).unwrap().unwrap();
    let initial = hash();
    apply(&db, vec![document("a", "one two")]);
    let first = hash();
    assert_ne!(first, initial);
    apply(&db, vec![document("a", "two one")]);
    assert_ne!(hash(), first);
    apply(&db, vec![document("a", "one two")]);
    assert_eq!(hash(), first);
    apply(&db, vec![index("p.text", "a", None)]);
    assert_eq!(hash(), initial);
    assert!(snapshot(&db)
        .read_search_documents(&scope(), "p.text")
        .unwrap()
        .is_empty());
}

#[test]
fn malformed_index_update_rolls_back_graph_audit_log_and_receipt() {
    let db = store();
    let count = db.block_count();
    let mut missing = key("n", vec![]);
    missing.entity = None;
    let mut crossed = key("n", vec![]);
    crossed.scope = ScopeId("b".into());
    let mut both = key("n", vec![]);
    if let Value::Map(v) = &mut both.payload {
        v.insert("document".into(), Value::Str("text".into()));
    }
    let mut no_index = index("p.text", "n", None);
    no_index.payload = Value::Map(BTreeMap::new());
    for bad in [
        missing,
        crossed,
        both,
        no_index,
        index("text", "n", Some(("document", Value::Null))),
        index("text", "n", Some(("document", Value::Int(1)))),
        index("text", "n", Some(("terms", Value::Map(BTreeMap::new())))),
    ] {
        let batch = ScopedChangeSet {
            patches: vec![
                put("n", 1),
                PatchOp::PutAudit {
                    key: "x".into(),
                    value: Value::Int(1),
                },
            ],
            outbox: vec![notify(), key("n", vec![Value::Int(1)]), bad],
        };
        let err = db
            .commit("main", Revision(0), batch, receipt("try"))
            .unwrap_err();
        assert_eq!(err.code, ErrorCode::SchemaInvalid);
        assert_eq!(snapshot(&db).revision(), Revision(0));
        assert_eq!(snapshot(&db).read_audit("x").unwrap(), None);
        assert_eq!(snapshot(&db).scope_root_hash(&scope()).unwrap(), None);
        assert!(db.outbox().is_empty());
        assert!(db.get_receipt("try").unwrap().is_none());
        assert_eq!(db.block_count(), count);
    }
}

#[test]
fn repeated_document_replacements_match_reference_over_many_revisions() {
    let db = store();
    let mut expected = BTreeMap::new();
    let mut seed = 1u32;
    for round in 0..20 {
        let mut entries = vec![];
        for _ in 0..100 {
            seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
            let id = format!("n{}", seed % 200);
            if seed % 7 == 1 {
                expected.remove(&entity(&id));
                entries.push(index("p.text", &id, None));
            } else {
                let text = format!("文 {round}\n{seed}");
                entries.push(document(&id, &text));
                expected.insert(entity(&id), text);
            }
        }
        apply(&db, entries);
        assert_eq!(
            snapshot(&db)
                .read_search_documents(&scope(), "p.text")
                .unwrap(),
            expected.clone().into_iter().collect::<Vec<_>>()
        );
    }
}
