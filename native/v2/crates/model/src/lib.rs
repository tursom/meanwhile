#![forbid(unsafe_code)]

use num_bigint::BigInt;
use num_rational::BigRational;
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, BTreeSet};
use thiserror::Error;

#[derive(Clone, Debug, Eq, PartialEq, Ord, PartialOrd, Hash, Serialize, Deserialize)]
#[serde(transparent)]
pub struct ScopeId(pub String);
#[derive(Clone, Debug, Eq, PartialEq, Ord, PartialOrd, Hash, Serialize, Deserialize)]
#[serde(transparent)]
pub struct NodeId(pub String);
#[derive(Clone, Debug, Eq, PartialEq, Ord, PartialOrd, Hash, Serialize, Deserialize)]
#[serde(transparent)]
pub struct EdgeId(pub String);
#[derive(Clone, Copy, Debug, Eq, PartialEq, Ord, PartialOrd, Hash, Serialize, Deserialize)]
pub struct CompTypeId(pub u32);
#[derive(Clone, Copy, Debug, Eq, PartialEq, Ord, PartialOrd, Hash, Serialize, Deserialize)]
pub struct Generation(pub u64);
#[derive(Clone, Copy, Debug, Eq, PartialEq, Ord, PartialOrd, Hash, Serialize, Deserialize)]
pub struct Revision(pub u64);
#[derive(Clone, Copy, Debug, Eq, PartialEq, Ord, PartialOrd, Hash, Serialize, Deserialize)]
pub struct Seq(pub u32);
#[derive(Clone, Copy, Debug, Eq, PartialEq, Ord, PartialOrd, Hash, Serialize, Deserialize)]
pub struct OverlayId(pub u32);
#[derive(Clone, Copy, Debug, Eq, PartialEq, Ord, PartialOrd, Hash, Serialize, Deserialize)]
pub struct Hash32(pub [u8; 32]);

// The newtype payload is a string, so it needs a separate field beside `kind`.
#[derive(Clone, Debug, Eq, PartialEq, Ord, PartialOrd, Hash, Serialize, Deserialize)]
#[serde(tag = "kind", content = "id", rename_all = "snake_case")]
pub enum EntityId {
    Node(NodeId),
    Edge(EdgeId),
}

#[derive(Clone, Debug, Eq, PartialEq, Ord, PartialOrd, Hash, Serialize, Deserialize)]
#[serde(tag = "origin", rename_all = "snake_case")]
pub enum EntityRef {
    Persistent { scope: ScopeId, id: EntityId },
    Ephemeral { overlay: OverlayId, id: EntityId },
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct Node {
    pub id: NodeId,
    pub generation: Generation,
    pub components: BTreeMap<CompTypeId, Value>,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct Edge {
    pub id: EdgeId,
    pub src: NodeId,
    pub dst: NodeId,
    pub generation: Generation,
    #[serde(with = "edge_components")]
    pub components: BTreeMap<CompTypeId, Value>,
}

mod edge_components {
    use super::*;
    type Components = BTreeMap<CompTypeId, Value>;

    fn validate(map: &Components) -> Result<(), &'static str> {
        if map.is_empty() {
            Err("empty edge components")
        } else {
            Ok(())
        }
    }

    pub fn serialize<S: serde::Serializer>(map: &Components, s: S) -> Result<S::Ok, S::Error> {
        validate(map).map_err(serde::ser::Error::custom)?;
        map.serialize(s)
    }

    pub fn deserialize<'de, D: serde::Deserializer<'de>>(d: D) -> Result<Components, D::Error> {
        let map = Components::deserialize(d)?;
        validate(&map).map_err(serde::de::Error::custom)?;
        Ok(map)
    }

    #[test]
    fn rejects_empty_edge_components_but_allows_overflow_ids() {
        use serde::de::value::{Error, MapDeserializer};
        let empty = MapDeserializer::<_, Error>::new(std::iter::empty::<(u32, &str)>());
        assert_eq!(
            deserialize(empty).unwrap_err().to_string(),
            "empty edge components"
        );
        assert!(validate(&Components::from([(CompTypeId(128), Value::Null)])).is_ok());
    }
}

#[derive(Clone, Copy, Debug, Default, Eq, PartialEq, Hash, Serialize, Deserialize)]
pub struct CompBitset {
    pub lo: u64,
    pub hi: u64,
}

impl CompBitset {
    /// Returns false for overflow IDs. Callers check those in their sorted overflow list.
    pub fn insert(&mut self, id: CompTypeId) -> bool {
        match id.0 {
            0..=63 => self.lo |= 1 << id.0,
            64..=127 => self.hi |= 1 << (id.0 - 64),
            _ => return false,
        }
        true
    }

    pub fn contains(&self, id: CompTypeId) -> bool {
        match id.0 {
            0..=63 => self.lo & (1 << id.0) != 0,
            64..=127 => self.hi & (1 << (id.0 - 64)) != 0,
            _ => false,
        }
    }

    pub fn contains_all(&self, mask: CompBitset) -> bool {
        (self.lo & mask.lo) == mask.lo && (self.hi & mask.hi) == mask.hi
    }

    pub fn intersects(&self, mask: CompBitset) -> bool {
        (self.lo & mask.lo) != 0 || (self.hi & mask.hi) != 0
    }
}

/// `coeff * 10^scale`, rounded to 40 significant digits and stripped of trailing zeroes.
#[derive(Clone, Debug, Deserialize)]
#[serde(try_from = "decimal::Repr")]
pub struct Decimal40 {
    pub coeff: BigInt,
    pub scale: i32,
}

mod canonical;
mod decimal;

#[derive(Clone, Debug, Eq, PartialEq, Ord, PartialOrd, Serialize, Deserialize)]
#[serde(tag = "t", content = "v", rename_all = "snake_case")]
pub enum Value {
    Null,
    Bool(bool),
    Int(i64),
    Decimal(Decimal40),
    Rational(#[serde(with = "canonical::rational")] BigRational),
    Str(String),
    Ref(EntityRef),
    List(Vec<Value>),
    Map(BTreeMap<String, Value>),
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct SourceSpan {
    pub pack_id: String,
    pub rule: String,
    pub line: u32,
    pub col: u32,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "SCREAMING_SNAKE_CASE")]
pub enum ErrorCode {
    NotFound,
    Unauthorized,
    AuthEpochExpired,
    VersionConflict,
    IdempotencyConflict,
    SchemaInvalid,
    CompileError,
    CycleDetected,
    BudgetExceeded,
    ClaimConflict,
    EphemeralWriteForbidden,
    InvalidContinuation,
    GuardRejected,
    StorageCorrupt,
    InternalError,
}

#[derive(Clone, Debug, Error, Eq, PartialEq, Serialize, Deserialize)]
#[error("{code:?}: {message}")]
pub struct KernelError {
    pub code: ErrorCode,
    pub message: String,
    pub span: Option<SourceSpan>,
}

impl KernelError {
    pub fn new(code: ErrorCode, message: impl Into<String>) -> Self {
        Self {
            code,
            message: message.into(),
            span: None,
        }
    }
}

mod budget;
pub use budget::{BudgetKind, BudgetLimit, BudgetMeter};

#[derive(Clone, Copy, Debug, Eq, PartialEq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Purpose {
    UserQuery,
    UserWrite,
    AgentAssist,
    BackgroundSync,
    Export,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Ord, PartialOrd, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ActionPerm {
    Read,
    Write,
    Approve,
    Author,
    Export,
    SystemSync,
}

#[derive(Clone, Debug, Default, Eq, PartialEq, Serialize, Deserialize)]
pub struct ScopeGrant {
    pub perms: BTreeSet<ActionPerm>,
    pub allowed_tags: Option<BTreeMap<String, BTreeSet<String>>>,
    pub hidden_comps: BTreeSet<CompTypeId>,
    pub redacted_fields: BTreeMap<CompTypeId, BTreeSet<String>>,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct AuthorityToken {
    pub principal: String,
    pub purpose: Purpose,
    pub auth_epoch: u64,
    pub scope_grants: BTreeMap<ScopeId, ScopeGrant>,
}

#[derive(Clone, Debug, Eq, PartialEq, Ord, PartialOrd, Hash, Serialize, Deserialize)]
pub struct Claim {
    pub owner: EntityRef,
    pub path: Vec<String>,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct IndexHit {
    pub entity: EntityRef,
    pub sort_key: Vec<Value>,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct ComputeHit {
    pub entity: EntityRef,
    pub score: Option<Value>,
    pub depth: u32,
    pub via_edge: Option<EntityRef>,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct ComputeResult {
    pub items: Vec<ComputeHit>,
    pub complete: bool,
    pub truncated_by: Option<BudgetKind>,
    pub pending_overlay_refs: Vec<String>,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Ord, PartialOrd, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Direction {
    Outgoing,
    Incoming,
    Both,
}
