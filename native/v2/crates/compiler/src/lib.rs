#![forbid(unsafe_code)]

//! Deterministic validation and lowering of a closed set of blueprints.
//! Source map keys are expression IDs, then (in separate high-bit ranges)
//! `0x40000000 + graph_id`, `0x80000000 + declaration/statement ordinal`,
//! and `0xc0000000 + instruction ordinal` in expression table order.

mod cache;
mod passes;

pub use cache::PlanCache;
use meanwhile_blueprint::{BlueprintDoc, CompiledPackSet};
use meanwhile_model::KernelError;
pub use passes::migration;
use std::sync::Arc;

pub fn compile_pack_set(docs: &[BlueprintDoc]) -> Result<Arc<CompiledPackSet>, Vec<KernelError>> {
    passes::compile(docs, None).map_err(|error| vec![error])
}
