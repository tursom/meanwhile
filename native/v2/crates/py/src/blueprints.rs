//! Trusted MsgPack commands sharing the existing manage entry point. The
//! public host resolves documents and verifies both approvals. Only the native
//! compiler chooses IDs and only the runtime may produce component writes.
use super::*;
use meanwhile_model::{AuthorityToken, Hash32, Revision, Value};
use meanwhile_runtime::{evolution, horizon, transitions};
use meanwhile_store::{BlueprintChange, BlueprintLock, ManageCommand, Receipt, Snapshot};
use serde_json::{json, Value as Json};
use std::sync::Mutex;

fn conflict(message: &str) -> KernelError {
    KernelError::new(ErrorCode::VersionConflict, message)
}
fn corrupt() -> KernelError {
    KernelError::new(ErrorCode::StorageCorrupt, "invalid locked blueprint")
}
fn hex(id: Hash32) -> String {
    use std::fmt::Write;
    let mut result = String::from("sha256:");
    for byte in id.0 {
        write!(result, "{byte:02x}").unwrap();
    }
    result
}
fn parse_digest(s: &str) -> ResultOf<Hash32> {
    let s = s
        .strip_prefix("sha256:")
        .filter(|v| v.is_ascii() && v.len() == 64)
        .ok_or_else(|| invalid("invalid digest"))?;
    let mut bytes = [0; 32];
    for (i, b) in bytes.iter_mut().enumerate() {
        *b = u8::from_str_radix(&s[2 * i..2 * i + 2], 16).map_err(|_| invalid("invalid digest"))?;
    }
    Ok(Hash32(bytes))
}
fn document_strings(mut docs: Vec<Json>) -> Vec<String> {
    docs.sort_by(|l, r| l["pack"]["id"].as_str().cmp(&r["pack"]["id"].as_str()));
    docs.into_iter().map(|v| v.to_string()).collect()
}
fn make_lock(
    docs: Vec<Json>,
    mut roots: Vec<String>,
    packs: &CompiledPackSet,
    source: Option<&BlueprintLock>,
) -> BlueprintLock {
    roots.sort();
    BlueprintLock {
        docs: document_strings(docs),
        roots,
        layout: packs.comp_by_name.clone(),
        enum_layout: BlueprintLock::enum_layout_for(packs, source.map(|lock| &lock.enum_layout)),
        digest: packs.pack_digest,
        inherited: source.is_some(),
    }
}

pub(super) struct Programs {
    pub genesis: BlueprintLock,
    // Keep a small per-handle front cache to avoid parsing previously verified
    // documents on every turn. Compiled programs share the global PlanCache.
    recent: Mutex<Vec<(Hash32, Arc<CompiledPackSet>)>>,
}
impl Programs {
    pub fn new(bytes: &[u8], options: &Options, packs: &CompiledPackSet) -> ResultOf<Self> {
        #[derive(Deserialize)]
        struct Raw {
            #[serde(default, deserialize_with = "BlueprintDoc::deserialize_raw")]
            docs: Vec<Json>,
        }
        let raw: Raw = decode(bytes)?;
        let roots = options
            .roots
            .clone()
            .unwrap_or_else(|| packs.pack_order.iter().map(|p| p.0.clone()).collect());
        Ok(Self {
            genesis: make_lock(raw.docs, roots, packs, None),
            recent: Mutex::default(),
        })
    }
}

#[derive(Deserialize)]
#[serde(untagged)]
pub(super) enum Command {
    Store(ManageCommand),
    Blueprint(Box<Request>),
}

#[derive(Deserialize)]
#[serde(rename_all = "snake_case")]
enum Op {
    BlueprintState,
    BlueprintStudio,
    BlueprintGraph,
    BlueprintGraphEdit,
    BlueprintHorizon,
    BlueprintAffordance,
    BlueprintReceipt,
    BlueprintResolve,
    BlueprintPreview,
    BlueprintApply,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Request {
    cmd: Op,
    #[serde(default)]
    branch: String,
    at: Option<Revision>,
    expected_rev: Option<Revision>,
    #[serde(default)]
    source_lock_id: String,
    #[serde(default)]
    target_lock_id: String,
    #[serde(default)]
    request_id: String,
    #[serde(default)]
    request_digest: String,
    #[serde(default)]
    result_digest: String,
    #[serde(default)]
    report_digest: String,
    #[serde(default)]
    plan_digest: String,
    #[serde(default)]
    undo: bool,
    #[serde(default, deserialize_with = "BlueprintDoc::deserialize_raw")]
    docs: Vec<Json>,
    #[serde(default, deserialize_with = "BlueprintDoc::deserialize_raw")]
    stages: Vec<Vec<Json>>,
    #[serde(default)]
    stage_ids: Vec<BTreeMap<String, String>>,
    #[serde(default)]
    roots: Vec<String>,
    #[serde(default)]
    options: evolution::Options,
    graph: Option<meanwhile_runtime::graph_inspect::GraphInspectRequest>,
    graph_edit: Option<meanwhile_runtime::graph_edit::GraphEditRequest>,
    horizon: Option<horizon::HorizonEvalRequest>,
    affordance: Option<horizon::AffordanceEvalRequest>,
    expected_lock_id: Option<String>,
    token: Option<AuthorityToken>,
}

#[derive(Serialize)]
struct Evaluated<T> {
    revision: Revision,
    lock_id: String,
    #[serde(flatten)]
    result: T,
}

impl StoreHandle {
    pub(super) fn program(&self, snapshot: &dyn Snapshot) -> ResultOf<Arc<CompiledPackSet>> {
        let Some(lock) = snapshot.blueprint_lock() else {
            return Ok(self.packs.clone());
        };
        if !lock.inherited
            && lock.digest == self.packs.pack_digest
            && lock.layout == self.packs.comp_by_name
        {
            return Ok(self.packs.clone());
        }
        let key = lock.id();
        if let Some((_, packs)) = self
            .programs
            .recent
            .lock()
            .map_err(|_| corrupt())?
            .iter()
            .find(|(id, _)| *id == key)
        {
            return Ok(packs.clone());
        }
        let docs = lock
            .docs
            .iter()
            .map(|s| BlueprintDoc::from_json(s))
            .collect::<ResultOf<Vec<_>>>()?;
        let packs = if lock.inherited {
            PLANS
                .get_or_compile_inherited(&docs, &lock.layout)
                .map_err(|_| corrupt())?
        } else {
            compile(&docs)?
        };
        if packs.pack_digest != lock.digest || packs.comp_by_name != lock.layout {
            return Err(corrupt());
        }
        let mut cached = self.programs.recent.lock().map_err(|_| corrupt())?;
        if cached.len() >= 8 {
            cached.remove(0);
        }
        cached.push((key, packs.clone()));
        Ok(packs)
    }
    pub(super) fn manage(&self, db: &dyn WorldStore, cmd: Command) -> ResultOf<Vec<u8>> {
        let req = match cmd {
            Command::Store(cmd) => return encode(&db.manage(cmd)?),
            Command::Blueprint(req) => *req,
        };
        match req.cmd {
            Op::BlueprintReceipt => return receipt(db, &req.request_id),
            Op::BlueprintHorizon | Op::BlueprintAffordance => {
                let snap = db.open_snapshot(&req.branch, req.at)?;
                let lock = snap.blueprint_lock().unwrap_or(&self.programs.genesis);
                let lock_id = hex(lock.id());
                if req.expected_lock_id.is_some_and(|id| id != lock_id) {
                    return Err(conflict("blueprint lock changed"));
                }
                let packs = self.program(snap.as_ref())?;
                let revision = snap.revision();
                if matches!(req.cmd, Op::BlueprintHorizon) {
                    let input = req
                        .horizon
                        .ok_or_else(|| invalid("missing horizon request"))?;
                    let result =
                        self.runtime
                            .eval_horizon(snap.as_ref(), &packs, &lock.roots, input)?;
                    return encode(&Evaluated {
                        revision,
                        lock_id,
                        result,
                    });
                }
                let input = req
                    .affordance
                    .ok_or_else(|| invalid("missing affordance request"))?;
                let result =
                    self.runtime
                        .eval_affordance(snap.as_ref(), &packs, &lock.roots, input)?;
                encode(&Evaluated {
                    revision,
                    lock_id,
                    result,
                })
            }
            Op::BlueprintGraph => {
                let snap = db.open_snapshot(&req.branch, req.at)?;
                let packs = self.program(snap.as_ref())?;
                let graph_req = req.graph.ok_or_else(|| invalid("missing graph request"))?;
                return encode(&meanwhile_runtime::graph_inspect::inspect_graph(
                    snap.as_ref(),
                    &packs,
                    graph_req,
                )?);
            }
            Op::BlueprintGraphEdit => {
                let snap = db.open_snapshot(&req.branch, None)?;
                let lock = snap.blueprint_lock().unwrap_or(&self.programs.genesis);
                let lock_id = hex(lock.id());
                if req.expected_lock_id.is_some_and(|id| id != lock_id) {
                    return Err(conflict("blueprint lock changed"));
                }
                let packs = self.program(snap.as_ref())?;
                let edit_req = req
                    .graph_edit
                    .ok_or_else(|| invalid("missing graph_edit request"))?;
                return encode(&self.runtime.edit_graph(db, &packs, edit_req)?);
            }
            Op::BlueprintState | Op::BlueprintStudio => {
                let snap = db.open_snapshot(&req.branch, req.at)?;
                let packs = self.program(snap.as_ref())?;
                if matches!(req.cmd, Op::BlueprintStudio) {
                    return summary(&packs);
                }
                let lock = snap.blueprint_lock().unwrap_or(&self.programs.genesis);
                let undo = match db.undo_target(&req.branch, snap.revision()) {
                    Ok(at)
                        if db.open_snapshot(&req.branch, Some(at))?.blueprint_lock()
                            != snap.blueprint_lock() =>
                    {
                        Some(at)
                    }
                    Ok(_) => None,
                    Err(e)
                        if matches!(e.code, ErrorCode::NotFound | ErrorCode::VersionConflict) =>
                    {
                        None
                    }
                    Err(e) => return Err(e),
                };
                let docs = lock
                    .docs
                    .iter()
                    .map(|s| serde_json::from_str::<Json>(s).map_err(|_| corrupt()))
                    .collect::<ResultOf<Vec<_>>>()?;
                encode(
                    &json!({"revision":snap.revision(),"lock_id":hex(lock.id()),"roots":lock.roots,"docs":docs,"supported":snap.blueprint_lock().is_some(),"undo_target":undo,"inherited":lock.inherited}),
                )
            }
            _ => self.evolve(db, req),
        }
    }

    fn evolve(&self, db: &dyn WorldStore, req: Request) -> ResultOf<Vec<u8>> {
        let snapshot = db.open_snapshot(&req.branch, None)?;
        let source = snapshot
            .blueprint_lock()
            .ok_or_else(|| conflict("convert config/3 before changing blueprints"))?;
        let expected = snapshot.revision();
        if req.expected_rev != Some(expected) || req.source_lock_id != hex(source.id()) {
            return Err(conflict("blueprint source changed"));
        }
        let before = self.program(snapshot.as_ref())?;
        let mut stages = Vec::new();
        let (target, after) = if req.undo {
            let undo = db.undo_target(&req.branch, expected)?;
            let restored = db.open_snapshot(&req.branch, Some(undo))?;
            let lock = restored.blueprint_lock().ok_or_else(corrupt)?;
            if lock == source {
                return Err(invalid("ordinary undo must use the undo command"));
            }
            (lock.clone(), self.program(restored.as_ref())?)
        } else {
            if req.stages.len() >= 16 {
                return Err(KernelError::new(
                    ErrorCode::BudgetExceeded,
                    "too many migration stages",
                ));
            }
            let mut previous = before.clone();
            for documents in req.stages.iter().chain(std::iter::once(&req.docs)) {
                let docs = documents
                    .iter()
                    .map(|doc| {
                        serde_json::from_value::<BlueprintDoc>(doc.clone())
                            .map_err(|e| invalid(e.to_string()))
                    })
                    .collect::<ResultOf<Vec<_>>>()?;
                let packs = PLANS
                    .get_or_compile_inherited(&docs, &previous.comp_by_name)
                    .map_err(|e| {
                        e.into_iter()
                            .next()
                            .unwrap_or_else(|| invalid("invalid target program"))
                    })?;
                previous = packs.clone();
                stages.push(transitions::Stage { docs, packs });
            }
            (
                make_lock(req.docs, req.roots, &previous, Some(source)),
                previous,
            )
        };
        let target_id = hex(target.id());
        if matches!(req.cmd, Op::BlueprintResolve) {
            return encode(&json!({"target_lock_id":target_id,"revision":expected}));
        }
        if !req.target_lock_id.is_empty() && req.target_lock_id != target_id {
            return Err(conflict("target lock changed"));
        }
        let token = req
            .token
            .ok_or_else(|| invalid("missing blueprint authority"))?;
        let work = if req.undo {
            evolution::Prepared::default()
        } else {
            transitions::prepare(
                snapshot.as_ref(),
                &before,
                &stages,
                &token,
                req.options,
                &req.stage_ids,
            )?
        };
        let result = hex(transitions::result_digest(&encode(&(
            &req.source_lock_id,
            &target_id,
            expected,
            &work.patches,
            &work.rows,
            work.rebuild,
            &work.effects,
        ))?));
        let preview = matches!(req.cmd, Op::BlueprintPreview);
        if !preview && (req.result_digest != result || req.target_lock_id != target_id) {
            return Err(conflict("blueprint result changed"));
        }
        if req.request_id.is_empty() {
            return Err(invalid("empty blueprint request ID"));
        }
        // Intermediate documents never become world roots. Retain their actual
        // content with the receipt so an audit survives library withdrawal,
        // copying and archival. Source/final documents already live in CAS.
        let mut intermediate = BTreeMap::new();
        for (docs, ids) in req.stages.iter().zip(&req.stage_ids) {
            for doc in docs {
                let id = doc["pack"]["id"].as_str().ok_or_else(corrupt)?;
                let raw = doc.to_string();
                if !source.docs.contains(&raw) && !target.docs.contains(&raw) {
                    intermediate.insert(ids.get(id).ok_or_else(corrupt)?.clone(), Value::Str(raw));
                }
            }
        }
        if !preview {
            parse_digest(&req.plan_digest)?;
            parse_digest(&req.report_digest)?;
        }
        let receipt = Receipt {
            request_id: req.request_id,
            request_digest: if preview {
                Hash32([0; 32])
            } else {
                parse_digest(&req.request_digest)?
            },
            revision: expected,
            payload: Value::Map(BTreeMap::from([
                ("branch".into(), Value::Str(req.branch.clone())),
                ("source_lock_id".into(), Value::Str(req.source_lock_id)),
                ("target_lock_id".into(), Value::Str(target_id.clone())),
                ("report_digest".into(), Value::Str(req.report_digest)),
                ("principal".into(), Value::Str(token.principal)),
                ("plan_digest".into(), Value::Str(req.plan_digest)),
                ("result_digest".into(), Value::Str(result.clone())),
                (
                    "stages".into(),
                    Value::Str(json!(req.stage_ids).to_string()),
                ),
                ("intermediate".into(), Value::Map(intermediate)),
            ])),
        };
        let revision = db.evolve(BlueprintChange {
            branch: &req.branch,
            expected,
            source: source.id(),
            packs: &after,
            lock: target,
            patches: work.patches,
            rows: work.rows,
            rebuild: work.rebuild,
            undo: req.undo,
            receipt,
            preview,
        })?;
        encode(
            &json!({"revision":revision,"target_lock_id":target_id,"result_digest":result,"effects":work.effects,"replayed":false}),
        )
    }
}

fn receipt(db: &dyn WorldStore, id: &str) -> ResultOf<Vec<u8>> {
    if id.is_empty() {
        return Err(invalid("empty blueprint request ID"));
    }
    let Some(saved) = db.get_receipt(id)? else {
        return encode(&json!({}));
    };
    let Value::Map(payload) = saved.payload else {
        return Err(KernelError::new(
            ErrorCode::IdempotencyConflict,
            "request ID already used",
        ));
    };
    let mut value = json!({"revision":saved.revision,"request_digest":hex(saved.request_digest)});
    for name in [
        "branch",
        "source_lock_id",
        "target_lock_id",
        "report_digest",
    ] {
        let Some(Value::Str(field)) = payload.get(name) else {
            return Err(corrupt());
        };
        value[name] = json!(field);
    }
    encode(&value)
}
