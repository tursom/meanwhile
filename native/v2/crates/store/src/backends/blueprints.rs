//! config/4 keeps graph pages unchanged. Only revision rows gain a lock
//! address and a checksum covering the undo link. Document and lock objects
//! live in separate immutable namespaces and are shared across revisions.
use super::*;
use crate::blueprint::{doc_id, ABI};
use crate::{CompTypeId, EnumLayout};

pub(super) const CONFIG_V4: &[u8] = b"config/4";

impl Working {
    pub(super) fn evolve(
        &mut self,
        kv: &mut dyn Kv,
        change: BlueprintChange<'_>,
    ) -> Result<Revision> {
        let id = change.receipt.request_id.clone();
        if let Some(saved) = read_receipt(kv, &id)? {
            return self.state.replay_evolution(&saved, &change);
        }
        let prev = self.state.history.keys().next_back().copied();
        let (preview, undo) = (change.preview, change.undo);
        let mut paths = BlockCache::persistent();
        let rev = self.state.evolve(
            change,
            |r, record| record.header(kv, r),
            &mut Reader {
                kv,
                cache: &mut paths,
                depth: 0,
            },
        )?;
        if !preview {
            if !undo {
                write_lock(kv, &self.state.history[&rev].meta)?;
            }
            self.publish(kv, prev, Some(&id), self.state.outbox.len())?;
            // Edited headers can mix hydrated and cold paths. Never present
            // a partially hydrated tree as a fully resident snapshot.
            let root = &mut self.state.history.get_mut(&rev).ok_or_else(corrupt)?.root;
            Arc::make_mut(root.body.as_mut().ok_or_else(corrupt)?).release_pages();
            self.state.receipts.clear();
        }
        Ok(rev)
    }
}

pub(super) fn config(initial: &Root) -> Result<(&'static [u8], Vec<u8>)> {
    match &initial.meta.blueprint {
        Some(b) => Ok((
            CONFIG_V4,
            encode(&(ABI, b.id, b.metadata_hash, &initial.meta.bridges))?,
        )),
        None => Ok((CONFIG, encode(&initial.metadata())?)),
    }
}

#[derive(Serialize, Deserialize)]
struct Manifest {
    abi: String,
    docs: Vec<Hash32>,
    roots: Vec<String>,
    layout: BTreeMap<String, CompTypeId>,
    digest: Hash32,
    inherited: bool,
    #[serde(default, skip_serializing_if = "BTreeMap::is_empty")]
    enum_layout: EnumLayout,
}

#[cfg(test)]
#[test]
fn non_enum_manifest_keeps_the_six_field_wire_format() -> Result<()> {
    let legacy = encode(&(
        ABI,
        vec![Hash32([1; 32])],
        ["test"],
        BTreeMap::from([("test.Item", CompTypeId(138))]),
        Hash32([2; 32]),
        false,
    ))?;
    let manifest: Manifest = decode(&legacy)?;
    assert!(manifest.enum_layout.is_empty());
    assert_eq!(encode(&manifest)?, legacy);
    Ok(())
}

fn put_object(kv: &mut dyn Kv, address: Vec<u8>, bytes: &[u8]) -> Result<()> {
    match kv.get(&address)? {
        None => kv.put(&address, bytes),
        Some(existing) if existing == bytes => Ok(()),
        Some(_) => Err(corrupt()),
    }
}

pub(super) fn write_lock(kv: &mut dyn Kv, meta: &Metadata) -> Result<()> {
    write_objects(kv, meta, &mut BTreeSet::new())
}

pub(super) fn write_objects(
    kv: &mut dyn Kv,
    meta: &Metadata,
    written: &mut BTreeSet<Hash32>,
) -> Result<()> {
    let Some(binding) = &meta.blueprint else {
        return Ok(());
    };
    let lock = &binding.lock;
    let mut docs = Vec::with_capacity(lock.docs.len());
    for doc in &lock.docs {
        let id = doc_id(doc);
        // BlobDB snapshot reads cannot see inserts in the current batch.
        if written.insert(id) {
            put_object(kv, key(b'd', &id.0), doc.as_bytes())?;
        }
        docs.push(id);
    }
    let manifest = Manifest {
        abi: ABI.into(),
        docs,
        roots: lock.roots.clone(),
        layout: lock.layout.clone(),
        digest: lock.digest,
        inherited: lock.inherited,
        enum_layout: lock.enum_layout.clone(),
    };
    put_object(kv, key(b'l', &binding.id.0), &encode(&(manifest, meta))?)
}

pub(super) fn load_lock(kv: &dyn Kv, id: Hash32, initial: &Root) -> Result<Arc<Metadata>> {
    let bytes = kv.get(&key(b'l', &id.0))?.ok_or_else(corrupt)?;
    let (manifest, meta): (Manifest, Metadata) = decode(&bytes)?;
    if manifest.abi != ABI || initial.meta.bridges != meta.bridges {
        return Err(corrupt());
    }
    let mut docs = Vec::with_capacity(manifest.docs.len());
    for address in manifest.docs {
        let bytes = kv.get(&key(b'd', &address.0))?.ok_or_else(corrupt)?;
        let doc = String::from_utf8(bytes).map_err(|_| corrupt())?;
        if doc_id(&doc) != address {
            return Err(corrupt());
        }
        docs.push(doc);
    }
    let lock = BlueprintLock {
        docs,
        roots: manifest.roots,
        layout: manifest.layout,
        digest: manifest.digest,
        inherited: manifest.inherited,
        enum_layout: manifest.enum_layout,
    };
    let meta = meta.bind(lock).map_err(|_| corrupt())?;
    if meta.lock_id() != Some(id) {
        return Err(corrupt());
    }
    Ok(meta)
}

fn checksum(hash: Hash32, undo_to: Option<Revision>) -> Hash32 {
    (
        hash,
        (u8::from(undo_to.is_some()), undo_to.unwrap_or(Revision(0))),
    )
        .digest()
}

pub(super) fn encode_row(root: &Root, hash: Hash32, undo_to: Option<Revision>) -> Result<Vec<u8>> {
    match root.meta.lock_id() {
        Some(id) => encode(&(root, checksum(hash, undo_to), undo_to, id)),
        None => encode(&(root, hash, undo_to)),
    }
}

pub(super) fn decode_row(
    bytes: &[u8],
    initial: &Arc<Metadata>,
    resolve: impl FnOnce(Hash32) -> Result<Arc<Metadata>>,
) -> Result<(Root, Hash32, Option<Revision>)> {
    if initial.blueprint.is_none() {
        let (mut root, hash, undo_to): (Root, Hash32, Option<Revision>) = decode(bytes)?;
        root.meta = initial.clone();
        if root.digest() != hash {
            return Err(corrupt());
        }
        return Ok((root, hash, undo_to));
    }
    let (mut root, saved, undo_to, id): (Root, Hash32, Option<Revision>, Hash32) = decode(bytes)?;
    root.meta = resolve(id)?;
    let hash = root.digest();
    if root.meta.lock_id() != Some(id) || saved != checksum(hash, undo_to) {
        return Err(corrupt());
    }
    Ok((root, hash, undo_to))
}
