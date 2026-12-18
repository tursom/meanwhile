#![forbid(unsafe_code)]

//! Deterministic validation and lowering of a closed set of blueprints.
//! Source map keys are expression IDs, then (in separate high-bit ranges)
//! `0x40000000 + graph_id`, `0x80000000 + declaration/statement ordinal`,
//! and `0xc0000000 + instruction ordinal` in expression table order.

mod cache;
mod passes;

pub use cache::PlanCache;
use meanwhile_blueprint::{BlueprintDoc, CompiledPackSet};
use meanwhile_model::{CompTypeId, KernelError};
pub use passes::{evolution, migration};
use std::collections::BTreeMap;
use std::sync::Arc;

pub fn compile_pack_set(docs: &[BlueprintDoc]) -> Result<Arc<CompiledPackSet>, Vec<KernelError>> {
    passes::compile(docs, None, None).map_err(|error| vec![error])
}

/// Preserve every locked ID, then allocate missing components. An already
/// complete layout produces the same digest as the upgrade that created it.
/// A layout carries no prior schemas. Callers evolving a live graph must also
/// compare the source and destination component targets before publishing.
pub fn compile_inherited(
    docs: &[BlueprintDoc],
    layout: &BTreeMap<String, CompTypeId>,
) -> Result<Arc<CompiledPackSet>, Vec<KernelError>> {
    passes::compile(docs, Some(layout), None).map_err(|error| vec![error])
}
