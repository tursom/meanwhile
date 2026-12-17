#![forbid(unsafe_code)]

//! Ordered and full-text queries over a caller-selected, redacted snapshot.
//! A result is complete when no hits were omitted. A page limit alone leaves
//! `truncated_by` empty. Only exhausted work budgets set a `BudgetKind`.

use meanwhile_model::{BudgetKind, BudgetMeter, EntityRef, ErrorCode, KernelError, ScopeId, Value};
use serde::{Deserialize, Serialize};

mod analyze;
mod ordered;
mod pages;
pub mod scoring;
mod search;

pub use analyze::{postings, postings_with_analyzers};
pub use meanwhile_model::IndexHit;
pub use pages::{IndexPages, IndexPartition, OrderedIndex, SearchIndex};

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct IndexScanResult {
    pub hits: Vec<IndexHit>,
    pub complete: bool,
    pub truncated_by: Option<BudgetKind>,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct SearchHit {
    pub entity: EntityRef,
    pub score_micros: i64,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct SearchResult {
    pub hits: Vec<SearchHit>,
    pub complete: bool,
    pub truncated_by: Option<BudgetKind>,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub enum Bound {
    Unbounded,
    Included(Value),
    Excluded(Value),
}

/// Readers bind generations and redact rows (including term statistics) before
/// returning them. Ordered keys include the prefix. Postings use [`postings`].
pub trait IndexPageReader {
    fn read_ordered_entries(
        &self,
        scope: &ScopeId,
        index_name: &str,
        prefix: &[Value],
    ) -> Result<Vec<IndexHit>, KernelError>;

    fn read_search_postings(
        &self,
        scope: &ScopeId,
        search_name: &str,
        term: &str,
    ) -> Result<Vec<(EntityRef, u32)>, KernelError>;
}

pub struct IndexEngine;

// An overlay is scoped by the reader. Persistent rows carry their own scope.
fn in_scope(entity: &EntityRef, partition: &ScopeId) -> bool {
    match entity {
        EntityRef::Persistent { scope, .. } => scope == partition,
        EntityRef::Ephemeral { .. } => true,
    }
}

fn scan(budget: &mut BudgetMeter) -> Result<bool, KernelError> {
    match budget.charge(BudgetKind::Scans, 1) {
        Ok(()) => Ok(true),
        Err(e) if e.code == ErrorCode::BudgetExceeded => Ok(false),
        Err(e) => Err(e),
    }
}
