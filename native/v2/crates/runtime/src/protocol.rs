use super::*;
use meanwhile_index::SearchHit;
use meanwhile_store::DeliveryRecord;
use serde::{Deserialize, Serialize};

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct CommandCall {
    pub action: String, // "<pack>.<Action>"
    pub scope: ScopeId,
    pub args: BTreeMap<String, Value>,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct AnchorEdge {
    pub edge: Edge,
    pub src_ref: EntityRef, // 允许一端 Ephemeral、一端 Persistent
    pub dst_ref: EntityRef,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct EphemeralBatch {
    pub overlay_id: OverlayId,
    pub authority_scope: ScopeId,
    pub nodes: Vec<Node>,
    pub edges: Vec<Edge>,
    pub anchor_edges: Vec<AnchorEdge>,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct CommandBatch {
    pub request_id: String,
    pub commands: Vec<CommandCall>,
    pub overlays: Vec<EphemeralBatch>,
    pub budget: BudgetLimit,
    pub preview: bool, // true = 试算不落盘，不消费任务
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct ApplyRequest {
    pub branch: String,
    pub expected_rev: Revision,
    pub token: AuthorityToken,
    pub batch: CommandBatch,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct QueryRequest {
    pub branch: String,
    pub at: Option<Revision>,
    pub token: AuthorityToken,
    pub query: String, // "<pack>.<Query>" 或 "<pack>.<View>"
    pub params: BTreeMap<String, Value>,
    pub overlays: Vec<EphemeralBatch>,
    pub budget: BudgetLimit,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct ContinuationToken(pub String); // 进程内/签名绑定 (branch, rev, auth_epoch, op_id)

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct BarrierRequest {
    pub task_id: String,
    pub target_scope: ScopeId,
    pub reason: String,
    pub input_slice: Value, // 已经过 RedactingView 裁剪的冻结输入
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct OverlayRequest {
    pub evidence_ref: String,
    pub required_comps: Vec<String>,
    pub authority_scope: ScopeId,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct SearchRequest {
    pub search_index: String,
    pub query_text: String,
    pub authorized_scopes: Vec<ScopeId>,
    pub snapshot_rev: Revision,
    pub limit: u32,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum OverlayChunk {
    Loaded {
        evidence_ref: String,
        batch: EphemeralBatch,
    },
    Unavailable {
        evidence_ref: String,
        reason: String,
    },
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum SearchChunk {
    Loaded {
        search_index: String,
        indexed_rev: Revision,
        hits: Vec<SearchHit>,
    },
    Unavailable {
        search_index: String,
        reason: String,
    },
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum ResumePayload {
    BarrierReplies { replies: BTreeMap<String, Value> },
    Overlays { chunks: Vec<OverlayChunk> },
    Search { chunks: Vec<SearchChunk> },
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct ResumeRequest {
    pub token: AuthorityToken, // 必须校验 auth_epoch 未过期！
    pub continuation: ContinuationToken,
    pub payload: ResumePayload,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(tag = "status", rename_all = "snake_case")]
pub enum ApplyOutcome {
    Committed {
        revision: Revision,
        view_version: Hash32, // 仅散列 AuthorityToken 可见 Scope 根哈希！
        replayed: bool,
        deliveries: Vec<DeliveryRecord>,
        view_data: Value,
    },
    Suspended {
        continuation: ContinuationToken,
        barriers: Vec<BarrierRequest>,
        overlay_requests: Vec<OverlayRequest>,
        search_requests: Vec<SearchRequest>,
    },
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(tag = "status", rename_all = "snake_case")]
pub enum QueryOutcome {
    Done {
        revision: Revision,
        view_version: Hash32,
        data: Value,
        complete: bool,
        degraded: Option<String>,
    },
    NeedsOverlay {
        continuation: ContinuationToken,
        requests: Vec<OverlayRequest>,
    },
    NeedsSearch {
        continuation: ContinuationToken,
        requests: Vec<SearchRequest>,
    },
}
