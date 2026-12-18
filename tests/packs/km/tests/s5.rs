#![forbid(unsafe_code)]

use meanwhile_blueprint::{BlueprintDoc, CompiledPackSet};
use meanwhile_compiler::PlanCache;
use meanwhile_compute::OperatorRegistry;
use meanwhile_model::*;
use meanwhile_runtime::*;
use meanwhile_store::*;
use std::{collections::BTreeMap, sync::Arc};
use Value::*;

macro_rules! pack {
    ($path:literal) => {
        include_str!(concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/../../../packs/",
            $path,
            "/blueprint.yaml"
        ))
    };
}

const SLICE: [&str; 3] = [
    include_str!("../../../../schema/blueprints/std.time_wall.json"),
    pack!("km/api"),
    pack!("km/collab"),
];
const KM: [&str; 6] = [
    SLICE[0],
    SLICE[1],
    SLICE[2],
    pack!("km/git"),
    pack!("km/release"),
    pack!("km/check"),
];

fn compile(cache: &PlanCache, sources: &[&str]) -> Arc<CompiledPackSet> {
    let docs = sources
        .iter()
        .map(|s| {
            if s.trim_start().starts_with('{') {
                BlueprintDoc::from_json(s).unwrap()
            } else {
                BlueprintDoc::from_yaml(s).unwrap()
            }
        })
        .collect::<Vec<_>>();
    cache.get_or_compile(&docs).unwrap()
}

#[test]
fn slice_stays_standalone() {
    let plan = compile(&PlanCache::new(1), &SLICE);
    assert_eq!(plan.queries.len(), 5);
    assert_eq!(plan.pack_order.len(), 3);
}

#[test]
fn full_swap() {
    let plan = compile(&PlanCache::new(1), &KM);
    assert_eq!(plan.pack_order.len(), 6);
    assert!(plan.comp_schemas[&plan.comp_by_name["km.git.Parent"]].edge_index);
    for name in ["PageRun", "Exchange", "Invocation", "FlagEvaluation"] {
        assert!(plan.comp_schemas[&plan.comp_by_name[&format!("km.check.{name}")]].ephemeral);
    }
}

type Fields = BTreeMap<String, Value>;
trait Val {
    fn val(self) -> Value;
}
impl Val for &str {
    fn val(self) -> Value {
        Str(self.into())
    }
}
impl Val for i64 {
    fn val(self) -> Value {
        Int(self)
    }
}
impl Val for bool {
    fn val(self) -> Value {
        Bool(self)
    }
}
impl Val for Value {
    fn val(self) -> Value {
        self
    }
}
macro_rules! args {
    ($($k:ident: $v:expr),* $(,)?) => {
        Fields::from([$((stringify!($k).into(), Val::val($v))),*])
    };
}
macro_rules! m {
    ($($a:tt)*) => { Map(args!($($a)*)) };
}
fn scope() -> ScopeId {
    ScopeId("project".into())
}
fn n(id: &str) -> Value {
    Ref(EntityRef::Persistent {
        scope: scope(),
        id: EntityId::Node(NodeId(id.into())),
    })
}
fn e(id: &str) -> Value {
    Ref(EntityRef::Persistent {
        scope: scope(),
        id: EntityId::Edge(EdgeId(id.into())),
    })
}
fn entity(v: Value) -> EntityRef {
    let Ref(r) = v else {
        panic!("expected reference")
    };
    r
}
fn token() -> AuthorityToken {
    AuthorityToken {
        principal: "sync".into(),
        purpose: Purpose::BackgroundSync,
        auth_epoch: 1,
        scope_grants: BTreeMap::from([(
            scope(),
            ScopeGrant {
                perms: [
                    ActionPerm::Read,
                    ActionPerm::Write,
                    ActionPerm::Approve,
                    ActionPerm::SystemSync,
                ]
                .into(),
                ..Default::default()
            },
        )]),
    }
}
fn reader() -> AuthorityToken {
    AuthorityToken {
        principal: "reader".into(),
        purpose: Purpose::UserQuery,
        scope_grants: BTreeMap::from([(
            scope(),
            ScopeGrant {
                perms: [ActionPerm::Read].into(),
                ..Default::default()
            },
        )]),
        ..token()
    }
}
fn query(name: &str, params: Fields) -> QueryRequest {
    QueryRequest {
        branch: "main".into(),
        at: None,
        token: reader(),
        query: name.into(),
        params,
        overlays: vec![],
        budget: BudgetLimit::default(),
    }
}
fn call(name: &str, args: Fields) -> CommandCall {
    CommandCall {
        scope: scope(),
        action: name.into(),
        args,
    }
}
fn rows(out: QueryOutcome) -> Vec<Value> {
    let QueryOutcome::Done {
        data: List(v),
        complete: true,
        degraded: None,
        ..
    } = out
    else {
        panic!("unexpected outcome {out:?}")
    };
    v
}
fn field<'a>(row: &'a Value, key: &str) -> &'a Value {
    let Map(fields) = row else { panic!("{row:?}") };
    &fields[key]
}
fn col(rows: &[Value], key: &str) -> Vec<Value> {
    rows.iter().map(|r| field(r, key).clone()).collect()
}

struct World {
    rt: RuntimeEngine,
    plan: Arc<CompiledPackSet>,
    store: MemoryBackend,
}
impl World {
    fn new() -> Self {
        Self::with(&KM)
    }
    fn with(sources: &[&str]) -> Self {
        let cache = Arc::new(PlanCache::new(1));
        let plan = compile(&cache, sources);
        Self {
            rt: RuntimeEngine::new(cache, OperatorRegistry::with_builtins()),
            store: MemoryBackend::new(&plan, vec![]),
            plan,
        }
    }
    fn snapshot(&self) -> Box<dyn Snapshot> {
        self.store.open_snapshot("main", None).unwrap()
    }
    fn rev(&self) -> Revision {
        self.snapshot().revision()
    }
    fn comps<const N: usize>(&self, items: [(&str, Value); N]) -> BTreeMap<CompTypeId, Value> {
        items
            .into_iter()
            .map(|(key, v)| (self.plan.comp_by_name[key], v))
            .collect()
    }
    fn node<const N: usize>(&self, id: &str, items: [(&str, Value); N]) -> Node {
        Node {
            id: NodeId(id.into()),
            generation: Generation(1),
            components: self.comps(items),
        }
    }
    fn edge<const N: usize>(
        &self,
        id: &str,
        src: &str,
        dst: &str,
        items: [(&str, Value); N],
    ) -> Edge {
        Edge {
            id: EdgeId(id.into()),
            src: NodeId(src.into()),
            dst: NodeId(dst.into()),
            generation: Generation(1),
            components: self.comps(items),
        }
    }
    fn put<const N: usize>(&self, id: &str, items: [(&str, Value); N]) -> PatchOp {
        PatchOp::PutNode {
            scope: scope(),
            node: self.node(id, items),
        }
    }
    fn link<const N: usize>(
        &self,
        id: &str,
        src: &str,
        dst: &str,
        items: [(&str, Value); N],
    ) -> PatchOp {
        PatchOp::PutEdge {
            scope: scope(),
            edge: self.edge(id, src, dst, items),
        }
    }
    // Only structural facts / reserved IDs are imported. Domain mutations,
    // indexes, deliveries and verdicts must go through RuntimeEngine.
    fn seed(&self, patches: Vec<PatchOp>) {
        let revision = self.rev();
        self.store
            .commit(
                "main",
                revision,
                ScopedChangeSet {
                    patches,
                    outbox: vec![],
                },
                Receipt {
                    request_id: format!("import-{}", revision.0),
                    request_digest: Hash32([0; 32]),
                    revision,
                    payload: Null,
                },
            )
            .unwrap();
    }
    fn reserve(&self, ids: &[&str]) {
        self.seed(ids.iter().map(|id| self.put(id, [])).collect())
    }
    fn batch(&self, key: &str, commands: Vec<CommandCall>) -> ApplyRequest {
        ApplyRequest {
            branch: "main".into(),
            expected_rev: self.rev(),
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
    fn apply(&self, req: ApplyRequest) -> Result<ApplyOutcome, KernelError> {
        self.rt.apply(&self.store, &self.plan, req)
    }
    fn run(&self, key: &str, commands: Vec<CommandCall>) -> Vec<DeliveryRecord> {
        let ApplyOutcome::Committed {
            deliveries,
            replayed: false,
            ..
        } = self.apply(self.batch(key, commands)).unwrap()
        else {
            panic!("expected new commit")
        };
        deliveries
    }
    fn reject(&self, cmd: CommandCall) {
        let rev = self.rev();
        assert_eq!(
            self.apply(self.batch("reject", vec![cmd]))
                .unwrap_err()
                .code,
            ErrorCode::GuardRejected
        );
        assert_eq!(self.rev(), rev);
    }
    fn ask(&self, q: QueryRequest) -> Result<QueryOutcome, KernelError> {
        self.rt.query(&self.store, &self.plan, q)
    }
    fn get(&self, name: &str, params: Fields) -> Vec<Value> {
        rows(self.ask(query(name, params)).unwrap())
    }
    fn one(&self, name: &str, params: Fields) -> Value {
        let mut v = self.get(name, params);
        assert_eq!(v.len(), 1);
        v.pop().unwrap()
    }
    fn resume(&self, continuation: ContinuationToken, payload: ResumePayload) -> QueryOutcome {
        self.rt
            .resume_query(
                &self.store,
                &self.plan,
                ResumeRequest {
                    token: reader(),
                    continuation,
                    payload,
                },
            )
            .unwrap()
    }
}

#[path = "scenarios/checks.rs"]
mod checks;
#[path = "scenarios/risk.rs"]
mod risk;
#[path = "scenarios/structure.rs"]
mod structure;
#[path = "scenarios/team.rs"]
mod team;
#[path = "scenarios/trace.rs"]
mod trace;

fn local(overlay: u32, id: &str) -> EntityRef {
    EntityRef::Ephemeral {
        overlay: OverlayId(overlay),
        id: EntityId::Node(NodeId(id.into())),
    }
}
fn build(w: &World, id: &str) -> PatchOp {
    w.put(id, [("km.release.Build", m!(buildId:id,digest:id))])
}
fn activate(id: &str, artifact: &str, at: i64, traffic: &str) -> CommandCall {
    call(
        "km.release.Activate",
        args!(segment:n(id),environment:"test",service:"orders",scope:traffic,at:at,build:n(artifact),config:"cfg",proof:"router"),
    )
}
