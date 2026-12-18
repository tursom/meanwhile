use meanwhile_blueprint::{BlueprintDoc, CompiledPackSet};
use meanwhile_compiler::PlanCache;
use meanwhile_compute::OperatorRegistry;
use meanwhile_model::*;
use meanwhile_runtime::*;
use meanwhile_store::*;
use std::{collections::BTreeMap, sync::Arc};
use Value::{Bool, Int, List, Ref};

const RPG: [&str; 3] = [
    include_str!("../../../../../../schema/blueprints/std.time_stepped.json"),
    include_str!("../../../../../../schema/blueprints/std.spatial.json"),
    include_str!("../../../../../../schema/blueprints/std.speech.json"),
];
const KM: [&str; 3] = [
    include_str!("../../../../../../schema/blueprints/std.time_wall.json"),
    include_str!("../../../../../../packs/km/api/blueprint.yaml"),
    include_str!("../../../../../../packs/km/collab/blueprint.yaml"),
];
fn scope() -> ScopeId {
    ScopeId("visible".into())
}
fn token() -> AuthorityToken {
    AuthorityToken {
        principal: "test".into(),
        purpose: Purpose::UserWrite,
        auth_epoch: 3,
        scope_grants: BTreeMap::from([(
            scope(),
            ScopeGrant {
                perms: [ActionPerm::Read, ActionPerm::Write].into(),
                ..Default::default()
            },
        )]),
    }
}
fn text(s: &str) -> Value {
    Value::Str(s.into())
}
fn fields<const N: usize>(items: [(&str, Value); N]) -> BTreeMap<String, Value> {
    items.into_iter().map(|(k, v)| (k.into(), v)).collect()
}
fn map<const N: usize>(items: [(&str, Value); N]) -> Value {
    Value::Map(fields(items))
}
fn node_ref(name: &str) -> EntityRef {
    EntityRef::Persistent {
        scope: scope(),
        id: EntityId::Node(NodeId(name.into())),
    }
}
fn edge_ref(name: &str) -> EntityRef {
    EntityRef::Persistent {
        scope: scope(),
        id: EntityId::Edge(EdgeId(name.into())),
    }
}
fn node(name: &str) -> Value {
    Ref(node_ref(name))
}
fn call<const N: usize>(name: &str, args: [(&str, Value); N]) -> CommandCall {
    CommandCall {
        scope: scope(),
        action: name.into(),
        args: fields(args),
    }
}
fn query<const N: usize>(name: &str, params: [(&str, Value); N]) -> QueryRequest {
    QueryRequest {
        branch: "main".into(),
        at: None,
        token: token(),
        query: name.into(),
        params: fields(params),
        overlays: vec![],
        budget: BudgetLimit::default(),
    }
}
struct Case {
    rt: RuntimeEngine,
    store: Backend,
    _dir: Option<tempfile::TempDir>,
    packs: Arc<CompiledPackSet>,
}
impl Case {
    fn new(docs: &[&str]) -> Self {
        Self::with_bridges(docs, vec![])
    }
    fn with_bridges(docs: &[&str], bridges: Vec<BridgeSpec>) -> Self {
        let docs = docs
            .iter()
            .map(|s| {
                if s.trim_start().starts_with('{') {
                    BlueprintDoc::from_json(s).unwrap()
                } else {
                    BlueprintDoc::from_yaml(s).unwrap()
                }
            })
            .collect::<Vec<_>>();
        let cache = Arc::new(PlanCache::new(4));
        let packs = cache.get_or_compile(&docs).unwrap();
        let rt = RuntimeEngine::new(cache, OperatorRegistry::with_builtins());
        let (store, _dir) = backend(&packs, bridges);
        Self {
            rt,
            store,
            packs,
            _dir,
        }
    }
    fn id(&self, name: &str) -> CompTypeId {
        self.packs.comp_by_name[name]
    }
    fn put<const N: usize>(&self, name: &str, items: [(&str, Value); N]) -> PatchOp {
        PatchOp::PutNode {
            scope: scope(),
            node: Node {
                id: NodeId(name.into()),
                generation: Generation(1),
                components: items
                    .into_iter()
                    .map(|(key, v)| (self.id(key), v))
                    .collect(),
            },
        }
    }
    fn edge(&self, name: &str, src: &str, dst: &str, comp: &str, v: Value) -> PatchOp {
        PatchOp::PutEdge {
            scope: scope(),
            edge: Edge {
                id: EdgeId(name.into()),
                src: NodeId(src.into()),
                dst: NodeId(dst.into()),
                generation: Generation(1),
                components: BTreeMap::from([(self.id(comp), v)]),
            },
        }
    }
    fn snapshot(&self) -> Box<dyn Snapshot> {
        self.store.open_snapshot("main", None).unwrap()
    }
    fn seed(&self, patches: Vec<PatchOp>) {
        let revision = self.snapshot().revision();
        self.store
            .commit(
                "main",
                revision,
                ScopedChangeSet {
                    patches,
                    outbox: vec![],
                },
                Receipt {
                    revision,
                    request_id: format!("seed{}", revision.0),
                    request_digest: Hash32([0; 32]),
                    payload: Value::Null,
                },
            )
            .unwrap();
    }
    fn batch(&self, key: &str, commands: Vec<CommandCall>) -> ApplyRequest {
        ApplyRequest {
            branch: "main".into(),
            expected_rev: self.snapshot().revision(),
            token: token(),
            batch: CommandBatch {
                request_id: key.into(),
                commands,
                overlays: vec![],
                budget: BudgetLimit::default(),
                preview: false,
            },
        }
    }
    fn apply(&self, r: ApplyRequest) -> ApplyOutcome {
        self.rt.apply(&self.store, &self.packs, r).unwrap()
    }
    fn query(&self, r: QueryRequest) -> QueryOutcome {
        self.rt.query(&self.store, &self.packs, r).unwrap()
    }
    fn data(&self, r: QueryRequest) -> Value {
        let QueryOutcome::Done {
            data,
            complete: true,
            ..
        } = self.query(r)
        else {
            panic!("expected complete result")
        };
        data
    }
    fn answer(
        &self,
        continuation: ContinuationToken,
        payload: ResumePayload,
    ) -> Result<QueryOutcome, KernelError> {
        self.rt.resume_query(
            &self.store,
            &self.packs,
            ResumeRequest {
                continuation,
                token: token(),
                payload,
            },
        )
    }
}
mod component_ids {
    include!("component_ids.rs");
}
mod dependencies {
    include!("dependencies.rs");
}
mod enums {
    include!("enums.rs");
}
mod external {
    include!("external.rs");
}
mod indexes {
    include!("indexes.rs");
}
mod km {
    include!("km.rs");
}
mod rpg {
    include!("rpg.rs");
}
mod security {
    include!("security.rs");
}
