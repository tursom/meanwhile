use crate::blocks::{Block, BlockCache, Content};
use crate::graph::Root;
use crate::{
    BridgeSpec, KernelError, ManageCommand, OutboxEntry, Receipt, Revision, ScopedChangeSet,
    Snapshot, Value, WorldStore,
};
use meanwhile_blueprint::CompiledPackSet;
use meanwhile_model::ErrorCode;
use std::collections::BTreeMap;
use std::sync::{Arc, RwLock};

#[path = "backends/mod.rs"]
pub(crate) mod backends;
mod manage;

/// Clones share a store. The initial branch is `main` at revision zero. Commits,
/// forks and undos all allocate a fresh store-wide revision. A historical read
/// accepts any ancestor of the specified branch, including undone revisions.
///
/// Management results are `Value::Map`s. `ListBranches` returns `active`,
/// `branches` and `tags`. `Timeline` returns newest-first `entries` and a
/// nullable `next_cursor`. `Diff` returns `scopes` mapping each changed,
/// authorized scope to its `from` and `to` hashes. `Copy` forks the selected
/// history into an independent `main` accessible via [`Self::open_copy`].
/// Archive and restore require a persistent backend.
#[derive(Clone)]
pub struct MemoryBackend(Arc<RwLock<State>>);

#[derive(Clone)]
struct Record {
    root: Block<Root>,
    // Persistent history keeps ancestry even when the root body is evicted.
    parent: Option<Revision>,
    // History follows parent, but a second undo must continue backwards
    // through logical edits rather than undoing the previous undo.
    undo_to: Option<Revision>,
}

#[derive(Default)]
struct State {
    cache: BlockCache,
    history: BTreeMap<Revision, Record>,
    branches: BTreeMap<String, Revision>,
    tags: BTreeMap<String, Revision>,
    active: String,
    receipts: BTreeMap<String, Receipt>,
    outbox: Vec<OutboxEntry>,
    copies: BTreeMap<String, MemoryBackend>,
}

fn error(code: ErrorCode, message: &str) -> KernelError {
    KernelError::new(code, message)
}
fn poisoned<T>(_: std::sync::PoisonError<T>) -> KernelError {
    error(ErrorCode::InternalError, "memory store lock poisoned")
}

impl MemoryBackend {
    pub fn new(packs: &CompiledPackSet, bridges: Vec<BridgeSpec>) -> Self {
        let mut state = State {
            active: "main".into(),
            ..State::default()
        };
        state.publish("main", Root::initial(packs, bridges), None);
        Self(Arc::new(RwLock::new(state)))
    }

    /// Open the named in-memory destination of a successful `Copy` command.
    pub fn open_copy(&self, target_uri: &str) -> Result<Self, KernelError> {
        self.0
            .read()
            .map_err(poisoned)?
            .copies
            .get(target_uri)
            .cloned()
            .ok_or_else(|| error(ErrorCode::NotFound, "unknown copy"))
    }

    /// Inspect the global append-only log in sequence order, across branches.
    pub fn outbox(&self) -> Vec<OutboxEntry> {
        self.0
            .read()
            .unwrap_or_else(|e| e.into_inner())
            .outbox
            .clone()
    }

    /// Read strictly after the last observed sequence. Copies can contain gaps
    /// where the source log contained entries from sibling branches.
    pub fn read_outbox(&self, after_seq: u64, limit: u32) -> Result<Vec<OutboxEntry>, KernelError> {
        let state = self.0.read().map_err(poisoned)?;
        let start = state
            .outbox
            .partition_point(|entry| entry.outbox_seq <= after_seq);
        Ok(state.outbox[start..]
            .iter()
            .take(limit as usize)
            .cloned()
            .collect())
    }

    /// Distinct CAS blocks written by this backend, including revision roots.
    pub fn block_count(&self) -> usize {
        self.0.read().unwrap_or_else(|e| e.into_inner()).cache.len()
    }
}

impl State {
    fn next_revision(&self) -> Result<Revision, KernelError> {
        self.history
            .last_key_value()
            .and_then(|(last, _)| last.0.checked_add(1))
            .map(Revision)
            .ok_or_else(|| error(ErrorCode::InternalError, "revision exhausted"))
    }
    fn publish(&mut self, branch: &str, root: Root, undo_to: Option<Revision>) {
        let rev = root.revision;
        let parent = root.parent;
        let mut root = Block::new(root);
        root.seal(&mut self.cache);
        self.history.insert(
            rev,
            Record {
                root,
                parent,
                undo_to,
            },
        );
        self.branches.insert(branch.to_owned(), rev);
    }
    fn head(&self, branch: &str) -> Result<Revision, KernelError> {
        self.branches
            .get(branch)
            .copied()
            .ok_or_else(|| error(ErrorCode::NotFound, "unknown branch"))
    }
    fn check_head(&self, branch: &str, expected: Revision) -> Result<(), KernelError> {
        if self.head(branch)? != expected {
            return Err(error(ErrorCode::VersionConflict, "stale branch head"));
        }
        Ok(())
    }
    fn lineage(&self, start: Revision) -> impl Iterator<Item = Revision> + '_ {
        std::iter::successors(Some(start), |r| self.history[r].parent)
    }
    fn resolve(&self, branch: &str, at: Option<Revision>) -> Result<Revision, KernelError> {
        let head = self.head(branch)?;
        let Some(at) = at else {
            return Ok(head);
        };
        // Branches are never removed. With a single branch every retained
        // revision is an ancestor (including a copy with sparse numbering).
        if self.branches.len() == 1 && at <= head && self.history.contains_key(&at) {
            return Ok(at);
        }
        self.lineage(head)
            .take_while(|r| *r >= at)
            .find(|r| *r == at)
            .ok_or_else(|| error(ErrorCode::NotFound, "revision outside branch history"))
    }
}

impl WorldStore for MemoryBackend {
    fn open_snapshot(
        &self,
        branch: &str,
        at: Option<Revision>,
    ) -> Result<Box<dyn Snapshot>, KernelError> {
        let state = self.0.read().map_err(poisoned)?;
        let rev = state.resolve(branch, at)?;
        Ok(Box::new(state.history[&rev].root.clone()))
    }
    fn get_receipt(&self, request_id: &str) -> Result<Option<Receipt>, KernelError> {
        Ok(self
            .0
            .read()
            .map_err(poisoned)?
            .receipts
            .get(request_id)
            .cloned())
    }
    fn commit(
        &self,
        branch: &str,
        expected_rev: Revision,
        changeset: ScopedChangeSet,
        receipt: Receipt,
    ) -> Result<Revision, KernelError> {
        self.0.write().map_err(poisoned)?.commit(
            branch,
            expected_rev,
            changeset,
            receipt,
            &mut crate::blocks::Resident,
        )
    }
    fn manage(&self, cmd: ManageCommand) -> Result<Value, KernelError> {
        self.0
            .write()
            .map_err(poisoned)?
            .manage(cmd, |_, record| Ok(record.root.clone()))
    }
}

impl State {
    fn commit(
        &mut self,
        branch: &str,
        expected_rev: Revision,
        mut changeset: ScopedChangeSet,
        mut receipt: Receipt,
        loader: &mut impl crate::blocks::Loader,
    ) -> Result<Revision, KernelError> {
        let state = self;
        // Replay precedes the CAS check. Retrying after a lost response normally
        // presents the old expected revision, even when another writer won later.
        if let Some(saved) = state.receipts.get(&receipt.request_id) {
            if saved.request_digest != receipt.request_digest {
                return Err(error(
                    ErrorCode::IdempotencyConflict,
                    "request ID reused with a different digest",
                ));
            }
            return Ok(saved.revision);
        }
        state.check_head(branch, expected_rev)?;
        crate::graph::persistent(&receipt.payload)?;
        let rev = state.next_revision()?;
        let base = &state.history[&expected_rev].root;
        // An import with pinned audit rows establishes the workspace baseline.
        // Undoing that revision would make its manifest impossible to reopen.
        let pinned = receipt.request_id.is_empty()
            && expected_rev == Revision(0)
            && changeset
                .patches
                .iter()
                .any(|patch| matches!(patch, crate::PatchOp::PutAudit { .. }));
        let mut root = base.successor(rev, expected_rev);
        root.apply_with(base, &mut changeset, loader)?;
        let mut seq = state.outbox.last().map_or(0, |e| e.outbox_seq);
        for entry in &mut changeset.outbox {
            seq = seq
                .checked_add(1)
                .ok_or_else(|| error(ErrorCode::InternalError, "outbox exhausted"))?;
            entry.outbox_seq = seq;
            entry.revision = rev;
        }
        receipt.revision = rev;
        state.publish(branch, root, (!pinned).then_some(expected_rev));
        state.outbox.extend(changeset.outbox);
        state.receipts.insert(receipt.request_id.clone(), receipt);
        Ok(rev)
    }
}
