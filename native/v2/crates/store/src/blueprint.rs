//! Immutable input to revision-local compilation. JSON is normalized by the
//! trusted caller. A document's identity does not depend on the other packs.
use crate::blocks::Content;
use crate::{CompTypeId, Hash32, OutboxEntry, PatchOp, Receipt, Revision};
use meanwhile_blueprint::{CompiledPackSet, EnumTable};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, BTreeSet};

pub(crate) const ABI: &str = "meanwhile/blueprint-lock/v1\0compiler/1\0vm/1\0";

/// Fully qualified enum name to members in storage ID order, including retired IDs.
pub type EnumLayout = BTreeMap<String, Vec<String>>;

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct BlueprintLock {
    pub docs: Vec<String>,
    pub roots: Vec<String>,
    pub layout: BTreeMap<String, CompTypeId>,
    pub digest: Hash32,
    pub inherited: bool,
    #[serde(default, skip_serializing_if = "BTreeMap::is_empty")]
    pub enum_layout: EnumLayout,
}

pub(crate) fn doc_id(doc: &String) -> Hash32 {
    let mut hash = Sha256::new();
    hash.update(b"meanwhile/blueprint-document/json/v1\0");
    doc.encode(&mut hash);
    Hash32(hash.finalize().into())
}

impl BlueprintLock {
    pub fn enum_layout_for(packs: &CompiledPackSet, previous: Option<&EnumLayout>) -> EnumLayout {
        enum_layout_for(&packs.enums, previous)
    }

    pub fn id(&self) -> Hash32 {
        let mut hash = Sha256::new();
        hash.update(ABI);
        (self.docs.len() as u64).encode(&mut hash);
        for doc in &self.docs {
            doc_id(doc).encode(&mut hash);
        }
        self.roots.encode(&mut hash);
        self.layout.encode(&mut hash);
        self.digest.encode(&mut hash);
        u8::from(self.inherited).encode(&mut hash);
        // Keep existing locks without enums byte-for-byte compatible.
        if !self.enum_layout.is_empty() {
            self.enum_layout.encode(&mut hash);
        }
        Hash32(hash.finalize().into())
    }
}

pub(crate) fn enum_layout_for(enums: &EnumTable, previous: Option<&EnumLayout>) -> EnumLayout {
    let mut layout = previous.cloned().unwrap_or_default();
    for (name, spec) in enums {
        // The compiler merges extensions into a sorted set. Only the new
        // suffix follows that order; retired slots are never reused.
        let known: BTreeSet<_> = previous
            .and_then(|old| old.get(name))
            .into_iter()
            .flatten()
            .collect();
        layout.entry(name.clone()).or_default().extend(
            spec.values
                .iter()
                .filter(|value| !known.contains(value))
                .cloned(),
        );
    }
    layout
}

/// Prepared by the trusted runtime against `expected`. Rows update local
/// indexes only. An undo derives the entire graph from the store's undo link.
pub struct BlueprintChange<'a> {
    pub branch: &'a str,
    pub expected: Revision,
    pub source: Hash32,
    pub packs: &'a CompiledPackSet,
    pub lock: BlueprintLock,
    pub patches: Vec<PatchOp>,
    pub rows: Vec<OutboxEntry>,
    pub rebuild: bool,
    pub undo: bool,
    pub receipt: Receipt,
    pub preview: bool,
}

#[cfg(test)]
#[test]
fn explicit_empty_lock_has_a_stable_identity_and_checks_the_digest() {
    use crate::{MemoryBackend, WorldStore};
    let packs = CompiledPackSet::default();
    let mut lock = BlueprintLock {
        docs: vec![],
        roots: vec![],
        layout: BTreeMap::new(),
        enum_layout: BlueprintLock::enum_layout_for(&packs, None),
        digest: packs.pack_digest,
        inherited: false,
    };
    let id: String = lock.id().0.iter().map(|b| format!("{b:02x}")).collect();
    assert_eq!(
        id,
        "e13f5159bb0316ef1a9fb0dc6dc67dcaa20e6e82eb33f0363ec0b2341084051f"
    );
    let db = MemoryBackend::new_locked(&packs, vec![], lock.clone()).unwrap();
    let snapshot = db.open_snapshot("main", None).unwrap();
    assert_eq!(snapshot.blueprint_lock(), Some(&lock));
    lock.inherited = true;
    assert_ne!(lock.id(), snapshot.blueprint_lock().unwrap().id());
    lock.digest = Hash32([1; 32]);
    assert!(MemoryBackend::new_locked(&packs, vec![], lock).is_err());
}
