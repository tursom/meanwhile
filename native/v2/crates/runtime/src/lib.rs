#![forbid(unsafe_code)]
//! In-memory execution facade. No store lock is held while waiting on a host.
use meanwhile_blueprint::CompiledPackSet;
use meanwhile_compiler::PlanCache;
pub use meanwhile_compute::OperatorRegistry;
use meanwhile_model::*;
use meanwhile_store::{Snapshot, WorldStore};
use sha2::{Digest, Sha256};
use std::collections::{hash_map::RandomState, BTreeMap, BTreeSet};
use std::hash::BuildHasher;
use std::sync::{Arc, Mutex};

mod checks;
#[cfg(test)]
mod continuation_tests;
mod eval;
pub mod evolution;
pub mod graph_edit;
pub mod graph_inspect;
pub mod horizon;
pub mod transitions;
pub use checks::check_component;
pub use eval::{validate_value, validate_value_in, validate_value_with_schema};
mod pipeline;
mod protocol;
mod query;
mod view;
pub use pipeline::migration::rebuild_index_rows;
pub(crate) use pipeline::TransactionPipeline;
pub use protocol::*;
use query::QueryEngine;

enum Pending {
    Apply(Box<TransactionPipeline>),
    Query(Box<QueryEngine>),
}
struct Suspended {
    branch: String,
    revision: Revision,
    token: AuthorityToken,
    visible: Hash32,
    digest: Hash32,
    state: Pending,
}
#[derive(Default)]
struct ContinuationTable {
    next: u64,
    // A claimed slot still counts towards capacity while its reply is checked.
    entries: BTreeMap<String, Option<Suspended>>,
}

pub struct RuntimeEngine {
    _plan_cache: Arc<PlanCache>,
    protected: BTreeSet<EntityRef>,
    operators: OperatorRegistry,
    continuations: Mutex<ContinuationTable>,
}
fn invalid() -> KernelError {
    KernelError::new(ErrorCode::InvalidContinuation, "invalid continuation")
}
fn bad_reply() -> KernelError {
    KernelError::new(
        ErrorCode::InvalidContinuation,
        "invalid reply, retry with the same continuation",
    )
}
fn missing() -> KernelError {
    KernelError::new(ErrorCode::NotFound, "not found")
}
fn check_lock(snapshot: &dyn Snapshot, packs: &CompiledPackSet) -> Result<(), KernelError> {
    let locks = snapshot.locked_packs();
    if snapshot
        .blueprint_lock()
        .is_some_and(|lock| lock.digest != packs.pack_digest)
        || !locks.is_empty()
            && (locks.len() != packs.pack_order.len()
                || locks
                    .iter()
                    .zip(&packs.pack_order)
                    .any(|((id, v, d), (name, version))| {
                        id != name || v != version || *d != packs.pack_digest
                    }))
    {
        return Err(KernelError::new(
            ErrorCode::VersionConflict,
            "pack lock mismatch",
        ));
    }
    Ok(())
}
impl RuntimeEngine {
    /// Resolve the exact program for a suspended query or write. The atomic
    /// claim, authorization and current-head check still happen in `take`.
    pub fn continuation_position(
        &self,
        key: &ContinuationToken,
    ) -> Result<(String, Revision), KernelError> {
        let table = self.continuations.lock().map_err(|_| invalid())?;
        let active = table
            .entries
            .get(&key.0)
            .and_then(Option::as_ref)
            .ok_or_else(invalid)?;
        Ok((active.branch.clone(), active.revision))
    }

    pub fn new(plan_cache: Arc<PlanCache>, operators: OperatorRegistry) -> Self {
        Self {
            _plan_cache: plan_cache,
            protected: BTreeSet::new(),
            operators,
            continuations: Mutex::default(),
        }
    }
    /// References pinned by the workspace host must survive structural edits.
    pub fn with_protected_entities(mut self, entities: BTreeSet<EntityRef>) -> Self {
        self.protected = entities;
        self
    }
    pub fn apply(
        &self,
        store: &dyn WorldStore,
        packs: &CompiledPackSet,
        req: ApplyRequest,
    ) -> Result<ApplyOutcome, KernelError> {
        TransactionPipeline::apply(self, store, packs, req)
    }
    pub fn query(
        &self,
        store: &dyn WorldStore,
        packs: &CompiledPackSet,
        req: QueryRequest,
    ) -> Result<QueryOutcome, KernelError> {
        let snapshot = store.open_snapshot(&req.branch, req.at)?;
        check_lock(snapshot.as_ref(), packs)?;
        QueryEngine::execute(self, snapshot, packs, req)
    }
    fn suspend(
        &self,
        branch: &str,
        token: &AuthorityToken,
        snapshot: &dyn Snapshot,
        packs: &CompiledPackSet,
        state: Pending,
    ) -> Result<ContinuationToken, KernelError> {
        let visible = view::view_version(snapshot, token)?;
        let revision = snapshot.revision();
        let mut table = self.continuations.lock().map_err(|_| invalid())?;
        if table.entries.len() >= 4096 {
            return Err(KernelError::new(
                ErrorCode::BudgetExceeded,
                "continuation capacity",
            ));
        }
        table.next = table.next.checked_add(1).ok_or_else(invalid)?;
        let mut h = Sha256::new();
        for _ in 0..4 {
            h.update(RandomState::new().hash_one(table.next).to_be_bytes());
        }
        h.update(branch);
        h.update(revision.0.to_be_bytes());
        h.update(token.auth_epoch.to_be_bytes());
        h.update(table.next.to_be_bytes());
        let key = hex::encode(h.finalize());
        table.entries.insert(
            key.clone(),
            Some(Suspended {
                branch: branch.into(),
                revision,
                token: token.clone(),
                visible,
                digest: packs.pack_digest,
                state,
            }),
        );
        Ok(ContinuationToken(key))
    }
    fn take<T>(
        &self,
        store: &dyn WorldStore,
        req: ResumeRequest,
        packs: &CompiledPackSet,
        apply: bool,
        prepare: impl FnOnce(&Pending, &dyn Snapshot, ResumePayload) -> Result<T, KernelError>,
    ) -> Result<(Pending, Box<dyn Snapshot>, T), KernelError> {
        let mut table = self.continuations.lock().map_err(|_| invalid())?;
        let key = &req.continuation.0;
        let slot = table.entries.get_mut(key).ok_or_else(invalid)?;
        let active = slot.as_ref().ok_or_else(invalid)?;
        if active.token.auth_epoch != req.token.auth_epoch {
            table.entries.remove(key);
            return Err(KernelError::new(
                ErrorCode::AuthEpochExpired,
                "authorization changed",
            ));
        }
        if req.token != active.token || packs.pack_digest != active.digest {
            return Err(invalid());
        }
        if matches!(active.state, Pending::Apply(_)) != apply {
            return Err(bad_reply());
        }
        let active = slot.take().ok_or_else(invalid)?;
        drop(table);

        // Never hold the table mutex across store reads or untrusted reply validation.
        // Snapshot errors are terminal. Only rejected input restores the untouched state.
        let checked = (|| {
            let at = (!apply).then_some(active.revision);
            let snapshot = store.open_snapshot(&active.branch, at)?;
            if snapshot.revision() != active.revision {
                return Err(KernelError::new(
                    ErrorCode::VersionConflict,
                    "branch advanced",
                ));
            }
            active.check(snapshot.as_ref(), packs)?;
            let reply = prepare(&active.state, snapshot.as_ref(), req.payload)?;
            Ok((snapshot, reply))
        })();
        let mut table = self.continuations.lock().map_err(|_| invalid())?;
        match checked {
            Err(error) if error.code == ErrorCode::InvalidContinuation => {
                table.entries.insert(key.clone(), Some(active));
                Err(error)
            }
            result => {
                table.entries.remove(key);
                result.map(|(snapshot, reply)| (active.state, snapshot, reply))
            }
        }
    }
    pub fn resume_apply(
        &self,
        store: &dyn WorldStore,
        packs: &CompiledPackSet,
        req: ResumeRequest,
    ) -> Result<ApplyOutcome, KernelError> {
        let (state, snapshot, reply) =
            self.take(store, req, packs, true, |state, _, payload| {
                let Pending::Apply(tx) = state else {
                    return Err(invalid());
                };
                tx.prepare_reply(payload)
            })?;
        let Pending::Apply(tx) = state else {
            return Err(invalid());
        };
        tx.resume(self, store, snapshot, packs, reply)
    }
    pub fn resume_query(
        &self,
        store: &dyn WorldStore,
        packs: &CompiledPackSet,
        req: ResumeRequest,
    ) -> Result<QueryOutcome, KernelError> {
        let (state, snapshot, reply) =
            self.take(store, req, packs, false, |state, snapshot, payload| {
                let Pending::Query(query) = state else {
                    return Err(invalid());
                };
                query.prepare_reply(snapshot, packs, payload)
            })?;
        let Pending::Query(query) = state else {
            return Err(invalid());
        };
        query.resume_query(self, snapshot, packs, reply)
    }
}
impl Suspended {
    fn check(&self, snapshot: &dyn Snapshot, packs: &CompiledPackSet) -> Result<(), KernelError> {
        check_lock(snapshot, packs)?;
        if self.visible != view::view_version(snapshot, &self.token)? {
            return Err(KernelError::new(
                ErrorCode::VersionConflict,
                "snapshot changed",
            ));
        }
        Ok(())
    }
}
