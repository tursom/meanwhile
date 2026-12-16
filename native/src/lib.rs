//! Versioned world storage and execution. Public entry points are for the trusted host.

pub use meanwhile_compute::query;
pub use meanwhile_vm::Plan;

pub mod actions;
mod blocks;
pub mod building;
pub mod cognition;
mod contributions;
pub mod evolution;
pub mod facets;
pub mod formula;
pub mod jobs;
pub mod journal;
pub mod life;
#[cfg(feature = "python")]
mod python;
mod recall;
pub mod resources;
pub mod rewrite;
mod settlement;
pub mod simulation;
pub mod spatial;
#[cfg(feature = "stage-timing")]
mod stages;
pub mod standard;
mod storage;
pub mod time;
mod transfer;
pub mod turn;
mod window;
mod world;
pub mod world_graph;

use serde_json::Value;
#[cfg(feature = "lsm")]
pub use storage::lsm::LsmKind;
#[cfg(feature = "sqlite")]
pub use world::copy::{copy_store, store_digest};
pub use world::{Candidate, Command, Engine, Intent, Outcome, Position, WorldStore};

#[derive(Debug, thiserror::Error)]
pub enum Error {
    #[error("invalid world: {0}")]
    Invalid(&'static str),
    #[error("missing reference")]
    Missing,
    #[error("conflict: {0}")]
    Conflict(&'static str),
    #[error("invalid block: {0}")]
    Codec(String),
    #[error("execution failed: {0}")]
    Execution(String),
    #[error(transparent)]
    Json(#[from] serde_json::Error),
    #[error(transparent)]
    Io(#[from] std::io::Error),
    #[cfg(feature = "sqlite")]
    #[error(transparent)]
    Database(#[from] rusqlite::Error),
    #[cfg(feature = "lsm")]
    #[error("RocksDB: {0}")]
    Rocks(#[from] rocksdb::Error),
    #[cfg(feature = "lsm")]
    #[error("Fjall: {0}")]
    Fjall(#[from] fjall::Error),
}
pub type Result<T> = std::result::Result<T, Error>;

fn encode(kind: u8, value: &Value) -> Result<Vec<u8>> {
    meanwhile_codec::encode(kind, value).map_err(Error::Codec)
}
fn decode(kind: u8, data: &[u8]) -> Result<Value> {
    meanwhile_codec::decode(kind, data).map_err(Error::Codec)
}
