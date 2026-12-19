use super::*;
use crate::PatchOp;
mod archives;
mod evolution;
mod locality;

#[test]
fn compact_values_round_trip() {
    use meanwhile_model::{EntityId, EntityRef, NodeId};
    let reference = Value::Ref(EntityRef::Persistent {
        scope: ScopeId("s".into()),
        id: EntityId::Node(NodeId("a".into())),
    });
    for value in [reference, Value::List(vec![Value::Null])] {
        let raw = encode(&value).unwrap();
        assert_eq!(decode::<Value>(&raw).unwrap(), value);
    }
    assert!(decode::<Value>(&encode(&["int"]).unwrap()).is_err());
}

#[test]
fn floats_use_numeric_messagepack_in_named_and_compact_values() {
    use meanwhile_model::FiniteF64;
    let value = Value::Float(FiniteF64::new(1.25).unwrap());
    assert_eq!(
        encode(&value).unwrap(),
        encode(&("float", 1.25f64)).unwrap()
    );
    let named = rmp_serde::to_vec_named(&value).unwrap();
    assert_eq!(rmp_serde::from_slice::<Value>(&named).unwrap(), value);
    let nested = Value::List(vec![value, Value::Null]);
    assert_eq!(decode::<Value>(&encode(&nested).unwrap()).unwrap(), nested);
    for bad in [f64::NAN, f64::INFINITY, f64::NEG_INFINITY] {
        assert!(decode::<Value>(&encode(&("float", bad)).unwrap()).is_err());
    }
    assert_eq!(
        decode::<Value>(&encode(&("float", -0.0f64)).unwrap()).unwrap(),
        Value::Float(FiniteF64::default())
    );
}

#[test]
fn packed_records_and_shared_receipt_ranges_round_trip() {
    for n in [4095, 4096, 4097, 65536] {
        let bytes: Vec<_> = (0..n).map(|i| (i % 16) as u8).collect();
        let packed = packing::pack(bytes.clone());
        assert_eq!(packing::unpack(&packed).unwrap().as_ref(), bytes);
        if n >= 4096 {
            assert!(packed.len() < bytes.len())
        }
    }
    for scheme in ["sqlite", "blobdb"] {
        if (scheme == "sqlite" && !cfg!(feature = "sqlite"))
            || (scheme == "blobdb" && !cfg!(feature = "blobdb"))
        {
            continue;
        }
        let dir = tempfile::tempdir().unwrap();
        let uri = format!("{scheme}:{}/db", dir.path().display());
        let (mut c, mut r) = update(1);
        let text = Value::Str("hello world ".repeat(128));
        c.patches.push(PatchOp::PutAudit {
            key: "x".into(),
            value: text.clone(),
        });
        r.payload = Value::List(vec![text.clone(), text]);
        open(&uri)
            .commit("main", Revision(0), c, r.clone())
            .unwrap();
        r.revision = Revision(1);
        assert_eq!(open(&uri).get_receipt("1").unwrap(), Some(r));
    }
}
use meanwhile_model::{CompTypeId, Generation, Node, NodeId, ScopeId};

// Fail inside the real transaction, after the physical write / batch append.
struct Fault<'a> {
    kv: &'a mut dyn Kv,
    after: u8,
}
impl Kv for Fault<'_> {
    fn get(&self, k: &[u8]) -> Result<Option<Vec<u8>>> {
        self.kv.get(k)
    }
    fn put(&mut self, k: &[u8], v: &[u8]) -> Result<()> {
        self.kv.put(k, v)?;
        if k[0] == self.after {
            return Err(error(ErrorCode::InternalError, "injected failure"));
        }
        Ok(())
    }
    fn scan(&self, p: &[u8], f: &mut Visit<'_>) -> Result<()> {
        self.kv.scan(p, f)
    }
}
fn open(uri: &str) -> PersistentBackend {
    PersistentBackend::open(uri, &CompiledPackSet::default(), vec![]).unwrap()
}
fn update(n: u8) -> (ScopedChangeSet, Receipt) {
    let scope = ScopeId("s".into());
    let value = Value::Int(n.into());
    (
        ScopedChangeSet {
            patches: vec![PatchOp::PutNode {
                scope: scope.clone(),
                node: Node {
                    id: NodeId("x".into()),
                    generation: Generation(1),
                    components: [(CompTypeId(1), value.clone())].into(),
                },
            }],
            outbox: vec![OutboxEntry {
                outbox_seq: 0,
                revision: Revision(0),
                scope,
                kind: "delivery_notify".into(),
                entity: None,
                payload: value.clone(),
            }],
        },
        Receipt {
            request_id: n.to_string(),
            request_digest: Hash32([n; 32]),
            revision: Revision(0),
            payload: value,
        },
    )
}
fn check(db: &PersistentBackend, n: u8) {
    let snap = db.open_snapshot("main", None).unwrap();
    assert_eq!(snap.revision(), Revision(n.into()));
    let node = snap
        .read_node(&ScopeId("s".into()), &NodeId("x".into()))
        .unwrap()
        .unwrap();
    assert_eq!(node.components[&CompTypeId(1)], Value::Int(n.into()));
    assert_eq!(
        db.get_receipt(&n.to_string()).unwrap().unwrap().revision,
        snap.revision()
    );
    assert!(db.get_receipt(&(n + 1).to_string()).unwrap().is_none());
    assert_eq!(db.read_outbox(0, 10).unwrap().len(), n as usize);
}

#[cfg(feature = "sqlite")]
#[test]
fn reopened_commit_does_not_read_an_unrelated_scope() {
    struct Exclude<'a> {
        kv: &'a mut dyn Kv,
        forbidden: Vec<u8>,
    }
    impl Kv for Exclude<'_> {
        fn get(&self, key: &[u8]) -> Result<Option<Vec<u8>>> {
            assert_ne!(key, self.forbidden);
            self.kv.get(key)
        }
        fn put(&mut self, key: &[u8], value: &[u8]) -> Result<()> {
            self.kv.put(key, value)
        }
        fn scan(&self, k: &[u8], f: &mut Visit<'_>) -> Result<()> {
            self.kv.scan(k, f)
        }
    }
    let dir = tempfile::tempdir().unwrap();
    let uri = format!("sqlite:{}/db", dir.path().display());
    let (mut c, r) = update(1);
    let hidden = ScopeId("other".into());
    let mut extra = c.patches[0].clone();
    let PatchOp::PutNode { scope, node } = &mut extra else {
        unreachable!()
    };
    node.generation = Generation(2);
    *scope = hidden.clone();
    c.patches.push(extra);
    open(&uri).commit("main", Revision(0), c, r).unwrap();
    let db = open(&uri);
    let hash = db
        .open_snapshot("main", None)
        .unwrap()
        .scope_root_hash(&hidden)
        .unwrap()
        .unwrap();
    let (c, r) = update(2);
    db.transaction(true, |w, kv| {
        let mut guarded = Exclude {
            kv,
            forbidden: key(b'b', &hash.0),
        };
        w.commit(&mut guarded, "main", Revision(1), c, r)?;
        Ok(())
    })
    .unwrap();
    check(&db, 2);
    let node = db
        .open_snapshot("main", None)
        .unwrap()
        .read_node(&hidden, &NodeId("x".into()))
        .unwrap()
        .unwrap();
    assert_eq!(node.components[&CompTypeId(1)], Value::Int(1));
}
fn durability(scheme: &str) {
    let dir = tempfile::tempdir().unwrap();
    let uri = format!("{scheme}:{}/db", dir.path().display());
    let db = open(&uri);
    let other = open(&uri);
    let (c, r) = update(1);
    db.commit("main", Revision(0), c, r).unwrap();
    check(&other, 1);
    let (c, r) = update(2);
    assert_eq!(
        other.commit("main", Revision(0), c, r).unwrap_err().code,
        ErrorCode::VersionConflict
    );
    let count = db.block_count().unwrap();
    drop((db, other));
    for after in *b"broqh" {
        let db = open(&uri);
        let (c, r) = update(2);
        let err = db
            .transaction(true, |w, kv| {
                w.commit(&mut Fault { kv, after }, "main", Revision(1), c, r)
            })
            .unwrap_err();
        assert_eq!(err.message, "injected failure");
        drop(db);
        let db = open(&uri);
        check(&db, 1);
        assert_eq!(db.block_count().unwrap(), count);
    }
    let (c, r) = update(2);
    open(&uri).commit("main", Revision(1), c, r).unwrap();
    check(&open(&uri), 2);
}
#[cfg(feature = "sqlite")]
#[test]
fn sqlite_faults() {
    durability("sqlite")
}
#[cfg(feature = "blobdb")]
#[test]
fn blobdb_faults() {
    durability("blobdb")
}

#[cfg(all(feature = "blobdb", feature = "sqlite"))]
#[test]
fn cross_backend_archive_and_damage() {
    use ManageCommand::*;
    let dir = tempfile::tempdir().unwrap();
    let path = |name: &str| dir.path().join(name).display().to_string();
    let db = open(&format!("sqlite:{}", path("db")));
    let (c, r) = update(1);
    db.commit("main", Revision(0), c, r).unwrap();
    let archive = Archive {
        archive_path: path("snap.zst"),
    };
    db.manage(archive.clone()).unwrap();
    assert_eq!(
        db.manage(archive).unwrap_err().code,
        ErrorCode::VersionConflict
    );
    let restore = |name: &str| Restore {
        archive_path: path("snap.zst"),
        target_uri: format!("blobdb:{}", path(name)),
    };
    db.manage(restore("new")).unwrap();
    check(&open(&format!("blobdb:{}", path("new"))), 1);
    assert_eq!(
        db.manage(restore("new")).unwrap_err().code,
        ErrorCode::VersionConflict
    );
    let mut data = std::fs::read(path("snap.zst")).unwrap();
    assert_eq!(data[..4], [0x28, 0xb5, 0x2f, 0xfd]);
    data.pop();
    std::fs::write(path("snap.zst"), data).unwrap();
    assert_eq!(
        db.manage(restore("bad")).unwrap_err().code,
        ErrorCode::StorageCorrupt
    );
    assert!(!Path::new(&path("bad")).exists());
    check(&db, 1);
}
