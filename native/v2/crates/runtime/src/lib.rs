#![forbid(unsafe_code)]
//! In-memory execution facade. No store lock is held while waiting on a host.
use meanwhile_blueprint::CompiledPackSet;
use meanwhile_compiler::PlanCache;
pub use meanwhile_compute::OperatorRegistry;
use meanwhile_model::*;
use meanwhile_store::{Snapshot, WorldStore};
use sha2::{Digest, Sha256};
use std::collections::{hash_map::RandomState, BTreeMap};
use std::hash::BuildHasher;
use std::sync::{Arc, Mutex};

mod eval;
mod pipeline;
mod protocol;
mod query;
mod view;
use pipeline::TransactionPipeline;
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
    entries: BTreeMap<String, Suspended>,
}

pub struct RuntimeEngine {
    _plan_cache: Arc<PlanCache>,
    operators: OperatorRegistry,
    continuations: Mutex<ContinuationTable>,
}
fn invalid() -> KernelError {
    KernelError::new(ErrorCode::InvalidContinuation, "invalid continuation")
}
fn missing() -> KernelError {
    KernelError::new(ErrorCode::NotFound, "not found")
}
fn check_lock(snapshot: &dyn Snapshot, packs: &CompiledPackSet) -> Result<(), KernelError> {
    let locks = snapshot.locked_packs();
    if !locks.is_empty()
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
    pub fn new(plan_cache: Arc<PlanCache>, operators: OperatorRegistry) -> Self {
        Self {
            _plan_cache: plan_cache,
            operators,
            continuations: Mutex::default(),
        }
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
            Suspended {
                branch: branch.into(),
                revision,
                token: token.clone(),
                visible,
                digest: packs.pack_digest,
                state,
            },
        );
        Ok(ContinuationToken(key))
    }
    fn take(
        &self,
        req: &ResumeRequest,
        packs: &CompiledPackSet,
        apply: bool,
    ) -> Result<Suspended, KernelError> {
        let mut table = self.continuations.lock().map_err(|_| invalid())?;
        let key = &req.continuation.0;
        let active = table.entries.get(key).ok_or_else(invalid)?;
        if active.token.auth_epoch != req.token.auth_epoch {
            table.entries.remove(key);
            return Err(KernelError::new(
                ErrorCode::AuthEpochExpired,
                "authorization changed",
            ));
        }
        if req.token != active.token
            || packs.pack_digest != active.digest
            || matches!(active.state, Pending::Apply(_)) != apply
        {
            return Err(invalid());
        }
        table.entries.remove(key).ok_or_else(invalid)
    }
    pub fn resume_apply(
        &self,
        store: &dyn WorldStore,
        packs: &CompiledPackSet,
        req: ResumeRequest,
    ) -> Result<ApplyOutcome, KernelError> {
        let active = self.take(&req, packs, true)?;
        let snapshot = store.open_snapshot(&active.branch, None)?;
        if snapshot.revision() != active.revision {
            return Err(KernelError::new(
                ErrorCode::VersionConflict,
                "branch advanced",
            ));
        }
        active.check(snapshot.as_ref(), packs)?;
        let Pending::Apply(tx) = active.state else {
            return Err(invalid());
        };
        tx.resume(self, store, snapshot, packs, req.payload)
    }
    pub fn resume_query(
        &self,
        store: &dyn WorldStore,
        packs: &CompiledPackSet,
        req: ResumeRequest,
    ) -> Result<QueryOutcome, KernelError> {
        let active = self.take(&req, packs, false)?;
        let snapshot = store.open_snapshot(&active.branch, Some(active.revision))?;
        active.check(snapshot.as_ref(), packs)?;
        let Pending::Query(query) = active.state else {
            return Err(invalid());
        };
        query.resume_query(self, snapshot, packs, req.payload)
    }
}
impl Suspended {
    fn check(&self, snapshot: &dyn Snapshot, packs: &CompiledPackSet) -> Result<(), KernelError> {
        check_lock(snapshot, packs)?;
        if self.visible != view::view_version(snapshot, &self.token)? {
            return Err(invalid());
        }
        Ok(())
    }
}
