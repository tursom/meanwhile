//! Offline only. The input is a disposable snapshot. A migration always creates
//! a separate store and never calls commit, allocates a revision or emits events.
use super::*;
use crate::{CompTypeId, EntityRef};
use sha2::{Digest, Sha256};

pub const RECEIPT_LOCK: &str = "meanwhile/migration/indexes-v1/receipt";
pub(super) const CONFIG_V2: &[u8] = b"config/2";
pub(crate) type Rows<'a> = dyn Fn(&dyn Snapshot, &EntityRef, &BTreeMap<CompTypeId, Value>, &mut Vec<OutboxEntry>) -> Result<()>
    + 'a;

#[derive(Serialize)]
pub struct Report {
    /// Old component numbering and pack digest, independent of storage format.
    pub legacy: bool,
    pub format: &'static str,
    pub revisions: usize,
    pub branches: BTreeMap<String, Revision>,
    pub receipts: usize,
    pub outbox: usize,
}

impl Report {
    pub fn needs_upgrade(&self) -> bool {
        self.legacy || !matches!(self.format.as_bytes(), CONFIG | blueprints::CONFIG_V4)
    }
}

/// Unpack into a disposable database without ever opening a config/2 store
/// through the runtime. Require the workspace's original pack and bridge lock.
pub fn unpack_copy(
    path: &str,
    uri: &str,
    packs: &CompiledPackSet,
    bridges: &[BridgeSpec],
) -> Result<()> {
    let config = encode(&Root::initial(packs, bridges.to_vec()).metadata())?;
    archive::restore_locked(path, uri, &config, &[CONFIG, CONFIG_V2])
}

/// Offline format-only conversion. Use the stopped config/3 input and its
/// exact manifest. The destination must be a fresh staging URI. Publish it
/// only after this function has verified every revision on a cold reopen.
pub fn convert_copy(
    uri: &str,
    destination: &str,
    packs: &CompiledPackSet,
    bridges: &[BridgeSpec],
    lock: BlueprintLock,
) -> Result<Report> {
    convert_locked(uri, destination, packs, bridges, lock, None)
}

/// Allow conversion of pre-document config/3 storage. The caller supplies
/// the same verified index builder used by the offline config/2 migration.
pub fn convert_indexed_copy(
    uri: &str,
    destination: &str,
    packs: &CompiledPackSet,
    bridges: &[BridgeSpec],
    lock: BlueprintLock,
    rows: &Rows<'_>,
) -> Result<Report> {
    convert_locked(uri, destination, packs, bridges, lock, Some(rows))
}

fn convert_locked(
    uri: &str,
    destination: &str,
    packs: &CompiledPackSet,
    bridges: &[BridgeSpec],
    lock: BlueprintLock,
    rows: Option<&Rows<'_>>,
) -> Result<Report> {
    if lock.inherited || lock.roots.len() != packs.pack_order.len() {
        return Err(error(
            ErrorCode::SchemaInvalid,
            "conversion requires all original packages as roots",
        ));
    }
    let before = Root::initial(packs, bridges.to_vec());
    let initial = Root::locked(packs, bridges.to_vec(), lock)?;
    let identity = packs.comp_by_name.values().map(|&id| (id, id)).collect();
    let (version, config) = blueprints::config(&initial)?;
    let mut expected = BTreeMap::new();
    let (head, log) = offline(uri, |kv| {
        if format(kv)? != CONFIG {
            return Err(error(
                ErrorCode::VersionConflict,
                "conversion requires config/3",
            ));
        }
        let mut old = load(kv, &before, CONFIG)?;
        let head = kv.get(HEAD)?.ok_or_else(corrupt)?;
        archive::destination(destination, |dest| {
            let (log, _, _) = logs(kv, &old, Some(dest))?;
            dest.put(version, &config)?;
            blueprints::write_lock(dest, &initial.meta)?;
            let mut writer = Writer {
                kv: dest,
                added: BTreeSet::new(),
                strings: vec![],
            };
            for rev in old.state.history.keys().copied().collect::<Vec<_>>() {
                let base = match old.resolve(kv, rev, None) {
                    Ok(root) => root,
                    Err(e) if e.code == ErrorCode::StorageCorrupt && rows.is_some() => {
                        // No unverified data is reused from the failed read. Resolve
                        // every child afresh, authenticating its legacy digest.
                        let mut graph = (*old.header(kv, rev)?).clone();
                        graph.read_posting_graph(&mut Reader {
                            kv,
                            cache: &mut BlockCache::default(),
                            depth: 0,
                        })?;
                        let mut rebuilt =
                            graph.rebuild(&before, &identity, None, rows.ok_or(e)?)?;
                        rebuilt.seal(&mut BlockCache::default());
                        graph.verify_rebuild(&rebuilt, &identity)?;
                        let hash = rebuilt.digest();
                        Block::addressed(rebuilt, hash)
                    }
                    Err(e) => return Err(e),
                };
                let undo = old.state.history[&rev].undo_to;
                let mut root = (*base).clone();
                root.meta = initial.meta.clone();
                let new_hash = root.digest();
                expected.insert(rev, (base.hash(), new_hash, undo));
                writer.revision(&Block::addressed(root, new_hash), undo)?;
            }
            dest.put(HEAD, &head)?;
            Ok((head, log))
        })
    })?;

    Db::open(destination)?.transaction(false, |kv| {
        if kv.get(version)? != Some(config) || kv.get(HEAD)?.as_ref() != Some(&head) {
            return Err(corrupt());
        }
        let mut new = Working::load(kv, &initial, decode(&head)?)?;
        let (verified_log, commits, outbox) = logs(kv, &new, None)?;
        if verified_log != log || expected.len() != new.state.history.len() {
            return Err(corrupt());
        }
        for (rev, (old_hash, new_hash, undo)) in expected {
            let block = new.resolve(kv, rev, None)?;
            if block.hash() != new_hash || new.state.history[&rev].undo_to != undo {
                return Err(corrupt());
            }
            // Resolve and verify every child CAS page first. Recomputing the
            // legacy digest now compares graph, indexes, inbox, audit and
            // ancestry verbatim, without retaining a second graph in memory.
            let mut unbound = (*block).clone();
            unbound.meta = before.meta.clone();
            if unbound.digest() != old_hash {
                return Err(corrupt());
            }
        }
        Ok(Report {
            legacy: false,
            format: "config/4",
            revisions: new.state.history.len(),
            branches: new.state.branches,
            receipts: commits.len(),
            outbox,
        })
    })
}

fn offline<T>(uri: &str, run: impl FnOnce(&dyn Kv) -> Result<T>) -> Result<T> {
    match uri.split_once(':') {
        #[cfg(feature = "sqlite")]
        Some(("sqlite", path)) => sqlite::offline(Path::new(path), run),
        #[cfg(feature = "blobdb")]
        Some(("blobdb", path)) => lsm::offline(Path::new(path), run),
        _ => {
            let _ = run;
            Err(error(ErrorCode::SchemaInvalid, "unsupported store URI"))
        }
    }
}

// Receipt encoding can point into an old CAS page. Materialize the complete
// receipt before copying, and compare the decoded bytes on cold verification.
pub(super) fn logs(
    kv: &dyn Kv,
    w: &Working,
    mut dest: Option<&mut dyn Kv>,
) -> Result<(Hash32, BTreeSet<Revision>, usize)> {
    let mut hash = Sha256::new();
    let mut emit = |k: &[u8], v: &[u8]| -> Result<()> {
        for part in [k, v] {
            hash.update((part.len() as u64).to_be_bytes());
            hash.update(part);
        }
        if let Some(db) = dest.as_deref_mut() {
            db.put(k, v)?;
        }
        Ok(())
    };
    let mut commits = BTreeSet::new();
    kv.scan(b"q", &mut |k, v| {
        let r = packing::read_receipt(kv, v)?;
        if k != key(b'q', r.request_id.as_bytes())
            || !w.state.history.contains_key(&r.revision)
            || r.revision == Revision(0)
            || !commits.insert(r.revision)
        {
            return Err(corrupt());
        }
        crate::graph::persistent(&r.payload)?;
        let record = &w.state.history[&r.revision];
        let parent = record.parent.ok_or_else(corrupt)?;
        if record.undo_to != Some(parent) {
            let prior = &w.state.history[&parent];
            let pinned =
                r.request_id.is_empty() && parent == Revision(0) && record.undo_to.is_none();
            if !pinned {
                // Only an approved cross-lock undo may carry both a receipt
                // and an inherited undo target. Verify the restored root too.
                let target = prior.undo_to.ok_or_else(corrupt)?;
                let restored = &w.state.history[&target];
                if prior.meta.lock_id() == record.meta.lock_id()
                    || record.undo_to != restored.undo_to
                    || restored
                        .header(kv, target)?
                        .successor(r.revision, parent)
                        .digest()
                        != record.root.hash()
                {
                    return Err(corrupt());
                }
            }
        }
        emit(k, &encode(&r)?)
    })?;
    let mut count = 0;
    let mut last = 0;
    let mut last_revision = Revision(0);
    kv.scan(b"o", &mut |k, v| {
        let row: OutboxEntry = decode(v)?;
        if k != key(b'o', &row.outbox_seq.to_be_bytes())
            || row.outbox_seq <= last
            || row.revision < last_revision
            || !commits.contains(&row.revision)
        {
            return Err(corrupt());
        }
        validate_historical_row(&row)?;
        last = row.outbox_seq;
        last_revision = row.revision;
        count += 1;
        emit(k, v)
    })?;
    if last != w.state.outbox.last().map_or(0, |e| e.outbox_seq) {
        return Err(corrupt());
    }
    for (&rev, record) in &w.state.history {
        // A fork/undo inherits an earlier undo target. A normal commit points
        // directly to its parent. A pinned import is the one exception.
        if rev.0 == 0 || commits.contains(&rev) {
            continue;
        }
        let parent = &w.state.history[&record.parent.ok_or_else(corrupt)?];
        if parent.meta.lock_id() != record.meta.lock_id()
            || (record.undo_to != parent.undo_to
                && !parent
                    .undo_to
                    .is_some_and(|r| record.undo_to == w.state.history[&r].undo_to))
        {
            return Err(corrupt());
        }
        // A pinned bootstrap has no undo target. Without its receipt it could
        // otherwise look like a fork from the empty genesis snapshot.
        if record.parent == Some(Revision(0)) {
            let initial = &w.state.history[&Revision(0)].root;
            if initial.successor(rev, Revision(0)).digest() != record.root.hash() {
                return Err(corrupt());
            }
        }
    }
    Ok((Hash32(hash.finalize().into()), commits, count))
}

// Logs are immutable, including old postings after an index-format upgrade.
// Authenticate the old payload shape without enabling it for current writes.
fn validate_historical_row(row: &OutboxEntry) -> Result<()> {
    if let Value::Map(fields) = &row.payload {
        if let Some(Value::Map(terms)) = fields.get("terms") {
            if row.kind != "index_upsert"
                || fields.len() != 2
                || !matches!(fields.get("index"), Some(Value::Str(name)) if !name.is_empty())
                || !matches!(&row.entity, Some(EntityRef::Persistent{scope,..}) if scope == &row.scope)
                || !terms.values().all(
                    |value| matches!(value, Value::Int(n) if *n > 0 && u32::try_from(*n).is_ok()),
                )
            {
                return Err(corrupt());
            }
            return Ok(());
        }
    }
    crate::indexes::Update::parse(row)?;
    Ok(())
}

fn format(kv: &dyn Kv) -> Result<&'static [u8]> {
    let mut found = None;
    let mismatch = || {
        error(
            ErrorCode::VersionConflict,
            "unknown or ambiguous store format",
        )
    };
    kv.scan(b"config/", &mut |k, _| {
        if found.is_some() {
            return Err(mismatch());
        }
        found = Some(match k {
            CONFIG => CONFIG,
            CONFIG_V2 => CONFIG_V2,
            _ => return Err(mismatch()),
        });
        Ok(())
    })?;
    found.ok_or_else(mismatch)
}

fn load(kv: &dyn Kv, initial: &Root, config: &[u8]) -> Result<Working> {
    if kv.get(config)? != Some(encode(&initial.metadata())?) {
        return Err(error(
            ErrorCode::VersionConflict,
            "store pack or bridge mismatch",
        ));
    }
    let w = Working::load(kv, initial, decode(&kv.get(HEAD)?.ok_or_else(corrupt)?)?)?;
    if w.state.history.get(&Revision(0)).map(|r| r.root.hash()) != Some(initial.digest()) {
        return Err(corrupt());
    }
    Ok(w)
}

fn resolve(w: &mut Working, kv: &dyn Kv, rev: Revision, config: &[u8]) -> Result<Record> {
    let root = if config == CONFIG_V2 {
        // Keep the original header and its hash intact for sibling revisions.
        let mut root = (*w.header(kv, rev)?).clone();
        root.upgrade_v2(&mut Reader {
            kv,
            cache: &mut w.state.cache,
            depth: 0,
        })?;
        root.seal(&mut BlockCache::default());
        let hash = root.digest();
        Block::addressed(root, hash)
    } else {
        w.resolve(kv, rev, None)?
    };
    Ok(Record {
        root,
        ..w.state.history[&rev].clone()
    })
}

/// Authenticate the original lock before opening a store with the regular API
/// (which can initialize an empty file). Check every root, even on sibling branches.
pub fn inspect_copy(
    uri: &str,
    legacy: &CompiledPackSet,
    current: Option<&CompiledPackSet>,
    bridges: &[BridgeSpec],
) -> Result<Report> {
    Db::open(uri)?.transaction(false, |kv| {
        let config = format(kv)?;
        let new = current.map(|p| Root::initial(p, bridges.to_vec()));
        let (mut w, legacy) = match new {
            Some(root) if kv.get(config)? == Some(encode(&root.metadata())?) => {
                (load(kv, &root, config)?, false)
            }
            _ => (
                load(kv, &Root::initial(legacy, bridges.to_vec()), config)?,
                true,
            ),
        };
        let (_, commits, outbox) = logs(kv, &w, None)?;
        for rev in w.state.history.keys().copied().collect::<Vec<_>>() {
            resolve(&mut w, kv, rev, config)?;
        }
        Ok(Report {
            legacy,
            format: std::str::from_utf8(config).map_err(|_| corrupt())?,
            revisions: w.state.history.len(),
            branches: w.state.branches,
            receipts: commits.len(),
            outbox,
        })
    })
}

/// Rebuild a checked legacy snapshot. The trusted caller supplies the runtime's
/// row builder for the strictly compiled target. Destination must not exist.
pub fn rebuild_copy(
    uri: &str,
    destination: &str,
    before: &CompiledPackSet,
    after: &CompiledPackSet,
    bridges: &[BridgeSpec],
    rows: &Rows<'_>,
) -> Result<()> {
    if before.pack_order != after.pack_order
        || before.comp_by_name.keys().ne(after.comp_by_name.keys())
    {
        return Err(error(
            ErrorCode::VersionConflict,
            "package or component set changed",
        ));
    }
    let layout: BTreeMap<_, _> = before
        .comp_by_name
        .iter()
        .map(|(name, id)| (*id, after.comp_by_name[name]))
        .collect();
    // Index repairs must not change field types, prerequisites, targets or
    // component meaning, even if another caller supplies the compiled plans.
    let mismatch = || error(ErrorCode::VersionConflict, "component schema changed");
    if layout.len() != before.comp_by_name.len()
        || layout.values().collect::<BTreeSet<_>>().len() != layout.len()
        || layout.len() != before.comp_schemas.len()
        || layout.len() != after.comp_schemas.len()
    {
        return Err(mismatch());
    }
    for (old, new) in &layout {
        let mut schema = before.comp_schemas.get(old).ok_or_else(mismatch)?.clone();
        for dep in &mut schema.requires {
            *dep = *layout.get(dep).ok_or_else(mismatch)?;
        }
        if encode(&schema)? != encode(after.comp_schemas.get(new).ok_or_else(mismatch)?)? {
            return Err(mismatch());
        }
    }
    let digest: String = before
        .pack_digest
        .0
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect();
    let ids = Value::List(layout.values().map(|id| Value::Int(id.0.into())).collect());
    let initial = Root::initial(after, bridges.to_vec());
    let source_root = Root::initial(before, bridges.to_vec());
    let same_pack = encode(&source_root.metadata())? == encode(&initial.metadata())?
        && before.comp_by_name == after.comp_by_name;
    if !same_pack && layout.keys().enumerate().any(|(i, id)| id.0 as usize != i) {
        return Err(error(
            ErrorCode::VersionConflict,
            "unexpected legacy ID layout",
        ));
    }
    let mut expected = BTreeMap::new();
    let (head, log, config) = Db::open(uri)?.transaction(false, |kv| {
        let config = format(kv)?;
        let mut w = load(kv, &source_root, config)?;
        let head = kv.get(HEAD)?.ok_or_else(corrupt)?;
        archive::destination(destination, |dest| {
            let (log, commits, _) = logs(kv, &w, Some(dest))?;
            dest.put(CONFIG, &encode(&initial.metadata())?)?;
            for rev in w.state.history.keys().copied().collect::<Vec<_>>() {
                let record = resolve(&mut w, kv, rev, config)?;
                let marker = (!same_pack && commits.contains(&rev)).then(|| {
                    Value::List(vec![
                        Value::Str(rev.0.to_string()),
                        Value::Str(digest.clone()),
                        ids.clone(),
                    ])
                });
                // The old postings do not contain original text. Build the new
                // documents from the authoritative graph, not from tokens.
                let mut root = if same_pack && config != CONFIG_V2 {
                    (*record.root).clone()
                } else {
                    record.root.rebuild(&initial, &layout, marker, rows)?
                };
                root.seal(&mut BlockCache::default());
                let hash = root.digest();
                expected.insert(rev, (hash, record.undo_to));
                root.walk(&mut Writer {
                    kv: dest,
                    added: BTreeSet::new(),
                    strings: vec![],
                })?;
                dest.put(
                    &key(b'r', &rev.0.to_be_bytes()),
                    &encode(&(&root, hash, record.undo_to))?,
                )?;
            }
            dest.put(HEAD, &head)?;
            Ok((head, log, config))
        })
    })?;
    // New connection, empty page cache. Compare every planned revision and
    // undo link, the entire catalog, receipt set and immutable outbox.
    Db::open(destination)?.transaction(false, |kv| {
        let mut w = load(kv, &initial, CONFIG)?;
        if format(kv)? != CONFIG
            || kv.get(HEAD)? != Some(head)
            || logs(kv, &w, None)?.0 != log
            || w.state.history.len() != expected.len()
        {
            return Err(corrupt());
        }
        Db::open(uri)?.transaction(false, |source| {
            let mut old = load(source, &source_root, config)?;
            for (rev, identity) in expected {
                let record = resolve(&mut w, kv, rev, CONFIG)?;
                if (record.root.hash(), record.undo_to) != identity {
                    return Err(corrupt());
                }
                let original = resolve(&mut old, source, rev, config)?;
                if same_pack && config != CONFIG_V2 && original.root.hash() != record.root.hash() {
                    return Err(corrupt());
                }
                original.root.verify_rebuild(&record.root, &layout)?;
            }
            Ok(())
        })
    })
}

#[cfg(all(test, feature = "sqlite"))]
#[test]
fn historical_pages_and_shared_receipts_are_verified_even_off_head() -> Result<()> {
    use crate::PatchOp;
    let tmp = tempfile::tempdir().unwrap();
    let uri = |name: &str| format!("sqlite:{}", tmp.path().join(name).display());
    let packs = CompiledPackSet::default();
    let open = |name| PersistentBackend::open(&uri(name), &packs, vec![]);
    let db = open("before")?;
    let text = Value::Str("hello world ".repeat(128));
    for (i, value) in [text.clone(), Value::Int(42)].into_iter().enumerate() {
        let changes = ScopedChangeSet {
            patches: vec![PatchOp::PutAudit {
                key: "x".into(),
                value: value.clone(),
            }],
            outbox: vec![],
        };
        let receipt = Receipt {
            request_id: i.to_string(),
            request_digest: Hash32([i as u8; 32]),
            revision: Revision(0),
            payload: Value::List(vec![value.clone(), value]),
        };
        db.commit("main", Revision(i as u64), changes, receipt)?;
    }
    let first = db.get_receipt("0")?;
    drop(db);
    let rebuild = || {
        rebuild_copy(
            &uri("before"),
            &uri("after"),
            &packs,
            &packs,
            &[],
            &|_, _, _, _| Ok(()),
        )
    };
    rebuild()?;
    assert_eq!(rebuild().unwrap_err().code, ErrorCode::VersionConflict);
    assert_eq!(open("after")?.get_receipt("0")?, first);
    let db = Db::open(&uri("before"))?;
    let address = key(b'b', &text.digest().0);
    db.transaction(true, |kv| {
        assert!(kv.get(b"q0")?.unwrap().starts_with(&[0xc1, 2]));
        // Detach the receipt so the only remaining reference is revision 1.
        kv.put(b"q0", &encode(&first.as_ref().unwrap())?)?;
        kv.put(&address, &encode(&Value::Int(0))?)
    })?;
    drop(db);
    assert!(inspect_copy(&uri("before"), &packs, None, &[]).is_err());
    assert_eq!(open("after")?.get_receipt("0")?, first);
    Ok(())
}
