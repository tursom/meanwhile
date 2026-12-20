#![forbid(unsafe_code)]
//! Versioned storage. Snapshots pin immutable blocks and take no read locks.

mod blocks;
mod blueprint;
#[cfg(feature = "graph-metrics")]
pub mod cache_trace;
mod graph;
mod indexes;
mod memory;
#[cfg(any(test, feature = "graph-metrics"))]
mod metrics;
mod pages;
#[path = "backends/read_cache.rs"]
mod read_cache;
#[cfg(feature = "graph-metrics")]
pub use metrics::{graph_metrics, graph_profile, patch_bytes, BlockStats, GraphProfile};

pub use blueprint::{BlueprintChange, BlueprintLock, EnumLayout};
pub use graph::EnumCodec;
pub use meanwhile_model::{Direction, IndexHit};
pub use memory::backends::migration;
#[cfg(feature = "graph-metrics")]
pub use memory::backends::prototype;
pub use memory::backends::PersistentBackend;
pub use memory::MemoryBackend;
pub use read_cache::ReadCacheStats;

use meanwhile_model::{
    CompBitset, CompTypeId, Edge, EdgeId, EntityId, EntityRef, Generation, Hash32, KernelError,
    Node, NodeId, Revision, ScopeId, Seq, Value,
};
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, BTreeSet};
use std::sync::Arc;

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct AdjEntry {
    pub edge_id: EdgeId,
    pub peer: NodeId,
    pub generation: Generation,
    pub comp_bitset: CompBitset,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct DeliveryRecord {
    pub delivery_id: String,
    pub target_scope: ScopeId,
    pub channel: String,
    pub at_rev: Revision,
    pub at_seq: Seq,
    pub payload: Value,
    pub provenance_occ_id: String,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct OutboxEntry {
    pub outbox_seq: u64,
    pub revision: Revision,
    pub scope: ScopeId,
    pub kind: String,
    pub entity: Option<EntityRef>,
    pub payload: Value,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct BridgeSpec {
    pub id: String,
    pub from_scope: ScopeId,
    pub to_scope: ScopeId,
    pub channel: String,
    pub allowed_fields: BTreeSet<String>,
}

pub type EntityVisitor<'a> =
    dyn FnMut(&EntityRef, &BTreeMap<CompTypeId, Value>, u64) -> Result<(), KernelError> + 'a;

fn unsupported() -> KernelError {
    KernelError::new(
        meanwhile_model::ErrorCode::GuardRejected,
        "blueprint evolution unavailable",
    )
}

pub trait Snapshot: Send + Sync {
    /// When present, packed reads keep component enum fields as integer IDs.
    /// Use only with this snapshot's codec; ordinary reads expose member names.
    fn enum_codec(&self) -> Option<&EnumCodec> {
        None
    }
    fn packed_node(&self, scope: &ScopeId, id: &NodeId) -> Result<Option<Arc<Node>>, KernelError> {
        self.read_node_arc(scope, id)
    }
    fn packed_edge(&self, scope: &ScopeId, id: &EdgeId) -> Result<Option<Arc<Edge>>, KernelError> {
        self.read_edge_arc(scope, id)
    }
    fn blueprint_lock(&self) -> Option<&BlueprintLock> {
        None
    }
    /// Trusted migration traversal. Scope, then nodes before edges, then ID.
    /// Propagate a visitor failure immediately, never return a partial success.
    fn visit_entities(&self, _visit: &mut EntityVisitor<'_>) -> Result<(), KernelError> {
        Err(unsupported())
    }
    /// Scope-bounded read traversal so unreadable scopes are never loaded.
    /// Visits nodes before edges in entity ID order.
    fn visit_scope_entities(
        &self,
        _scope: &ScopeId,
        _visit: &mut EntityVisitor<'_>,
    ) -> Result<(), KernelError> {
        Err(unsupported())
    }
    fn revision(&self) -> Revision;
    fn locked_packs(&self) -> &[(String, u32, Hash32)];
    fn bridges(&self) -> &[BridgeSpec];
    fn scope_root_hash(&self, scope: &ScopeId) -> Result<Option<Hash32>, KernelError>;
    fn read_node(&self, scope: &ScopeId, id: &NodeId) -> Result<Option<Node>, KernelError>;
    fn read_edge(&self, scope: &ScopeId, id: &EdgeId) -> Result<Option<Edge>, KernelError>;
    fn read_node_arc(
        &self,
        scope: &ScopeId,
        id: &NodeId,
    ) -> Result<Option<Arc<Node>>, KernelError> {
        Ok(self.read_node(scope, id)?.map(Arc::new))
    }
    fn read_edge_arc(
        &self,
        scope: &ScopeId,
        id: &EdgeId,
    ) -> Result<Option<Arc<Edge>>, KernelError> {
        Ok(self.read_edge(scope, id)?.map(Arc::new))
    }
    /// Zero-based page ordered by edge ID. `Some` selects an indexed bucket,
    /// `None` includes every edge. Each edge occurs once, even for self-loops.
    fn scan_adj(
        &self,
        scope: &ScopeId,
        node: &NodeId,
        dir: Direction,
        comp: Option<CompTypeId>,
        page: u32,
    ) -> Result<(Vec<AdjEntry>, bool), KernelError>;
    fn read_ordered_entries(
        &self,
        scope: &ScopeId,
        index_name: &str,
        prefix: &[Value],
    ) -> Result<Vec<IndexHit>, KernelError>;
    /// Complete, unmodified search documents in entity ID order.
    fn read_search_documents(
        &self,
        scope: &ScopeId,
        search_name: &str,
    ) -> Result<Vec<(EntityRef, String)>, KernelError>;
    /// `after_seq` is the number of deliveries already consumed in this scope.
    /// The transaction-local `at_seq` may repeat across revisions.
    fn read_inbox(
        &self,
        scope: &ScopeId,
        after_seq: u64,
        limit: u32,
    ) -> Result<Vec<DeliveryRecord>, KernelError>;
    fn read_audit(&self, key: &str) -> Result<Option<Value>, KernelError>;
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(tag = "op", rename_all = "snake_case")]
pub enum PatchOp {
    PutNode {
        scope: ScopeId,
        node: Node,
    },
    DeleteNode {
        scope: ScopeId,
        id: NodeId,
    },
    PutEdge {
        scope: ScopeId,
        edge: Edge,
    },
    DeleteEdge {
        scope: ScopeId,
        id: EdgeId,
    },
    SetComponent {
        scope: ScopeId,
        entity: EntityId,
        comp: CompTypeId,
        value: Value,
    },
    RemoveComponent {
        scope: ScopeId,
        entity: EntityId,
        comp: CompTypeId,
    },
    AppendInbox {
        scope: ScopeId,
        delivery: DeliveryRecord,
    },
    PutAudit {
        key: String,
        value: Value,
    },
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct ScopedChangeSet {
    pub patches: Vec<PatchOp>,
    pub outbox: Vec<OutboxEntry>,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct Receipt {
    pub request_id: String,
    pub request_digest: Hash32,
    pub revision: Revision,
    pub payload: Value,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(tag = "cmd", rename_all = "snake_case")]
pub enum ManageCommand {
    ListBranches,
    CreateBranch {
        name: String,
        from_branch: String,
        at: Option<Revision>,
    },
    SwitchBranch {
        name: String,
    },
    Tag {
        name: String,
        branch: String,
        at: Option<Revision>,
    },
    Undo {
        branch: String,
        expected_rev: Revision,
    },
    Timeline {
        branch: String,
        cursor: Option<String>,
        limit: u32,
    },
    Diff {
        from: Revision,
        to: Revision,
        authorized_scopes: BTreeSet<ScopeId>,
    },
    Copy {
        target_uri: String,
        branch: String,
        at: Option<Revision>,
    },
    Archive {
        archive_path: String,
    },
    Restore {
        archive_path: String,
        target_uri: String,
    },
}

pub trait WorldStore: Send + Sync {
    fn undo_target(&self, _branch: &str, _expected: Revision) -> Result<Revision, KernelError> {
        Err(unsupported())
    }
    fn evolve(&self, _change: BlueprintChange<'_>) -> Result<Revision, KernelError> {
        Err(unsupported())
    }
    fn open_snapshot(
        &self,
        branch: &str,
        at: Option<Revision>,
    ) -> Result<Box<dyn Snapshot>, KernelError>;
    fn get_receipt(&self, request_id: &str) -> Result<Option<Receipt>, KernelError>;
    fn commit(
        &self,
        branch: &str,
        expected_rev: Revision,
        changeset: ScopedChangeSet,
        receipt: Receipt,
    ) -> Result<Revision, KernelError>;
    fn manage(&self, cmd: ManageCommand) -> Result<Value, KernelError>;
}

/// Create bare identities on the initial main branch. The runtime reserves the
/// empty request ID. Concurrent initializations must agree on the exact set.
pub fn initialize_nodes(
    store: &dyn WorldStore,
    nodes: std::collections::BTreeMap<ScopeId, BTreeSet<NodeId>>,
) -> Result<Revision, KernelError> {
    let nodes = nodes
        .into_iter()
        .flat_map(|(scope, ids)| {
            ids.into_iter().map(move |id| {
                (
                    scope.clone(),
                    Node {
                        id,
                        generation: Generation(1),
                        components: Default::default(),
                    },
                )
            })
        })
        .collect();
    initialize_graph(store, nodes, vec![], vec![])
}

/// Trusted bootstrap only. The adapter resolves names and validates fields
/// before passing the complete initial graph to this single CAS publication.
pub fn initialize_graph(
    store: &dyn WorldStore,
    nodes: Vec<(ScopeId, Node)>,
    edges: Vec<(ScopeId, Edge)>,
    facets: Vec<(String, Value)>,
) -> Result<Revision, KernelError> {
    use blocks::Content;
    use meanwhile_model::ErrorCode;
    if store.open_snapshot("main", None)?.revision() != Revision(0) {
        return Err(KernelError::new(
            ErrorCode::VersionConflict,
            "store already initialized",
        ));
    }
    if nodes.is_empty() {
        return Err(KernelError::new(
            ErrorCode::SchemaInvalid,
            "empty initial node set",
        ));
    }
    let request_digest = (nodes.digest(), (edges.digest(), facets.digest())).digest();
    let patches = nodes
        .into_iter()
        .map(|(scope, node)| PatchOp::PutNode { scope, node })
        .chain(
            edges
                .into_iter()
                .map(|(scope, edge)| PatchOp::PutEdge { scope, edge }),
        )
        .chain(
            facets
                .into_iter()
                .map(|(key, value)| PatchOp::PutAudit { key, value }),
        )
        .collect();
    store.commit(
        "main",
        Revision(0),
        ScopedChangeSet {
            patches,
            outbox: vec![],
        },
        Receipt {
            request_id: String::new(),
            request_digest,
            revision: Revision(0),
            payload: Value::Null,
        },
    )
}
