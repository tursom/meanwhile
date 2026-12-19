#![forbid(unsafe_code)]

use meanwhile_blueprint::{mw, BlueprintDoc, CompiledPackSet};
use meanwhile_compiler::PlanCache;
use meanwhile_compute::OperatorRegistry;
use meanwhile_model::*;
use meanwhile_runtime::*;
use meanwhile_store::*;
use serde::Deserialize;
use std::{collections::BTreeMap, fs, path::Path, sync::Arc};

const ROOT: &str = concat!(env!("CARGO_MANIFEST_DIR"), "/../../..");
const STANDARD: &[&str] = &["time_stepped", "time_wall", "activities", "cognition"];
const CORE: &[&str] = &[
    "spatial",
    "inventory",
    "speech",
    "clothing",
    "physiology",
    "narrative",
];

mod scenarios;

fn directory(name: &str) -> std::path::PathBuf {
    Path::new(ROOT)
        .join("packs")
        .join(if STANDARD.contains(&name) {
            "std"
        } else {
            "rpg"
        })
        .join(name)
}

fn load(name: &str, docs: &mut BTreeMap<String, BlueprintDoc>) {
    if docs.contains_key(name) {
        return;
    }
    let path = directory(name).join("blueprint.mw");
    let src = fs::read_to_string(path).unwrap_or_else(|err| panic!("{name}: {err}"));
    let doc = mw::parse(&src)
        .unwrap_or_else(|err| panic!("{name}: {err}"))
        .blueprint()
        .unwrap_or_else(|err| panic!("{name}: {err}"));
    assert_eq!(doc.pack.id, format!("std.{name}"));
    let deps = doc.requires.clone();
    docs.insert(name.to_owned(), doc);
    for dep in deps {
        load(dep.id.strip_prefix("std.").unwrap(), docs);
    }
}

#[derive(Deserialize)]
#[serde(untagged)]
enum Literal {
    Bool(bool),
    Int(i64),
    Text(String),
    Null(()),
}
impl Literal {
    fn value(self, scope: &ScopeId) -> Value {
        match self {
            Self::Bool(b) => Value::Bool(b),
            Self::Int(i) => Value::Int(i),
            Self::Null(()) => Value::Null,
            Self::Text(s) => {
                let id = if let Some(id) = s.strip_prefix('@') {
                    EntityId::Node(NodeId(id.into()))
                } else if let Some(id) = s.strip_prefix('#') {
                    EntityId::Edge(EdgeId(id.into()))
                } else {
                    return Value::Str(s);
                };
                Value::Ref(EntityRef::Persistent {
                    scope: scope.clone(),
                    id,
                })
            }
        }
    }
}
type Fields = BTreeMap<String, Literal>;
type Components = BTreeMap<String, Fields>;
fn fields(scope: &ScopeId, row: Fields) -> BTreeMap<String, Value> {
    row.into_iter().map(|(k, v)| (k, v.value(scope))).collect()
}
fn components(
    plan: &CompiledPackSet,
    scope: &ScopeId,
    data: Components,
) -> BTreeMap<CompTypeId, Value> {
    data.into_iter()
        .map(|(name, row)| {
            let id = plan.comp_by_name[&name];
            let schema = &plan.comp_schemas[&id];
            let mut values = fields(scope, row);
            for (key, spec) in &schema.fields {
                let value = values.entry(key.clone()).or_insert_with(|| {
                    spec.default_literal()
                        .unwrap()
                        .unwrap_or_else(|| panic!("missing {name}.{key}"))
                });
                assert!(spec.in_bounds(value), "{name}.{key} out of bounds");
            }
            assert_eq!(values.len(), schema.fields.len(), "unknown field in {name}");
            (id, Value::Map(values))
        })
        .collect()
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Link {
    id: String,
    src: String,
    dst: String,
    components: Components,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Scene {
    nodes: Vec<String>,
    #[serde(default)]
    components: BTreeMap<String, Components>,
    #[serde(default)]
    edges: Vec<Link>,
    #[serde(default)]
    steps: Vec<Step>,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Call {
    action: String,
    #[serde(default)]
    args: Fields,
}
impl Call {
    fn command(self, scope: &ScopeId) -> CommandCall {
        CommandCall {
            action: self.action,
            scope: scope.clone(),
            args: fields(scope, self.args),
        }
    }
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Delivery {
    channel: String,
    fields: Fields,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Step {
    query: Option<String>,
    action: Option<String>,
    batch: Option<Vec<Call>>,
    #[serde(default)]
    args: Fields,
    expect: Option<Vec<Fields>>,
    error: Option<ErrorCode>,
    barrier: Option<String>,
    input: Option<Fields>,
    deliveries: Option<Vec<Delivery>>,
}
struct World {
    plan: Arc<CompiledPackSet>,
    rt: RuntimeEngine,
    store: MemoryBackend,
    token: AuthorityToken,
}
impl World {
    fn new(docs: Vec<BlueprintDoc>, bridges: Vec<BridgeSpec>) -> Self {
        let cache = Arc::new(PlanCache::new(1));
        let plan = cache.get_or_compile(&docs).unwrap();
        let store = MemoryBackend::new(&plan, bridges);
        Self {
            plan,
            store,
            rt: RuntimeEngine::new(cache, OperatorRegistry::with_builtins()),
            token: AuthorityToken {
                principal: "player".into(),
                auth_epoch: 1,
                purpose: Purpose::UserWrite,
                scope_grants: BTreeMap::new(),
            },
        }
    }
    fn snapshot(&self) -> Box<dyn Snapshot> {
        self.store.open_snapshot("main", None).unwrap()
    }
    fn seed(&mut self, scope: &ScopeId, mut scene: Scene, mut patches: Vec<PatchOp>) -> Vec<Step> {
        self.token.scope_grants.insert(
            scope.clone(),
            ScopeGrant {
                perms: [
                    ActionPerm::Read,
                    ActionPerm::Write,
                    ActionPerm::Author,
                    ActionPerm::Approve,
                    ActionPerm::SystemSync,
                ]
                .into(),
                ..Default::default()
            },
        );
        for name in scene.nodes {
            patches.push(PatchOp::PutNode {
                scope: scope.clone(),
                node: Node {
                    components: components(
                        &self.plan,
                        scope,
                        scene.components.remove(&name).unwrap_or_default(),
                    ),
                    id: NodeId(name),
                    generation: Generation(1),
                },
            });
        }
        assert!(scene.components.is_empty(), "unknown node in fixture");
        for e in scene.edges {
            patches.push(PatchOp::PutEdge {
                scope: scope.clone(),
                edge: Edge {
                    id: EdgeId(e.id),
                    src: NodeId(e.src),
                    dst: NodeId(e.dst),
                    generation: Generation(1),
                    components: components(&self.plan, scope, e.components),
                },
            });
        }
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
                    request_id: format!("seed-{}", scope.0),
                    request_digest: Hash32([0; 32]),
                    payload: Value::Null,
                },
            )
            .unwrap();
        scene.steps
    }
    fn request(&self, commands: Vec<CommandCall>) -> ApplyRequest {
        let expected_rev = self.snapshot().revision();
        ApplyRequest {
            branch: "main".into(),
            expected_rev,
            token: self.token.clone(),
            batch: CommandBatch {
                commands,
                request_id: format!("turn-{}", expected_rev.0),
                budget: BudgetLimit::default(),
                overlays: vec![],
                preview: false,
            },
        }
    }
    fn apply(&self, req: ApplyRequest) -> Result<ApplyOutcome, KernelError> {
        self.rt.apply(&self.store, &self.plan, req)
    }
    fn resume(&self, continuation: ContinuationToken, id: String) -> ApplyOutcome {
        self.rt
            .resume_apply(
                &self.store,
                &self.plan,
                ResumeRequest {
                    continuation,
                    token: self.token.clone(),
                    payload: ResumePayload::BarrierReplies {
                        replies: BTreeMap::from([(id, Value::Bool(true))]),
                    },
                },
            )
            .unwrap()
    }
    fn run(&self, scope: &ScopeId, steps: Vec<Step>) {
        for (n, s) in steps.into_iter().enumerate() {
            let before = self.snapshot().revision();
            if let Some(query) = s.query {
                eprintln!("{n}: {query}");
                assert!(
                    s.batch.is_none()
                        && s.action.is_none()
                        && s.deliveries.is_none()
                        && s.barrier.is_none()
                        && s.input.is_none()
                );
                let result = self.rt.query(
                    &self.store,
                    &self.plan,
                    QueryRequest {
                        branch: "main".into(),
                        at: None,
                        query,
                        params: fields(scope, s.args),
                        token: self.token.clone(),
                        overlays: vec![],
                        budget: BudgetLimit::default(),
                    },
                );
                if let Some(error) = s.error {
                    assert_eq!(result.unwrap_err().code, error);
                    continue;
                }
                let QueryOutcome::Done {
                    data,
                    complete: true,
                    ..
                } = result.unwrap()
                else {
                    panic!("incomplete query")
                };
                let expected = s
                    .expect
                    .unwrap()
                    .into_iter()
                    .map(|row| Value::Map(fields(scope, row)))
                    .collect();
                assert_eq!(data, Value::List(expected));
                continue;
            }
            assert!(s.expect.is_none());
            let calls = match (s.action, s.batch) {
                (Some(action), None) => vec![Call {
                    action,
                    args: s.args,
                }],
                (None, Some(batch)) if s.args.is_empty() => batch,
                _ => panic!("expected one action or batch"),
            };
            let req = self.request(calls.into_iter().map(|c| c.command(scope)).collect());
            eprintln!(
                "{n}: {:?}",
                req.batch
                    .commands
                    .iter()
                    .map(|c| &c.action)
                    .collect::<Vec<_>>()
            );
            let outcome = self.apply(req.clone());
            if let Some(error) = s.error {
                assert_eq!(outcome.unwrap_err().code, error);
                assert_eq!(self.snapshot().revision(), before);
                assert!(self
                    .store
                    .get_receipt(&req.batch.request_id)
                    .unwrap()
                    .is_none());
                continue;
            }
            let mut outcome = outcome.unwrap();
            if let Some(reason) = s.barrier {
                let ApplyOutcome::Suspended {
                    continuation,
                    mut barriers,
                    ..
                } = outcome
                else {
                    panic!("missing {reason}")
                };
                assert_eq!(self.snapshot().revision(), before);
                assert!(self
                    .store
                    .get_receipt(&req.batch.request_id)
                    .unwrap()
                    .is_none());
                assert_eq!(barriers.len(), 1);
                let b = barriers.pop().unwrap();
                assert_eq!(b.reason, reason);
                if let Some(input) = s.input {
                    assert_eq!(b.input_slice, Value::Map(fields(scope, input)));
                }
                outcome = self.resume(continuation, b.task_id);
            } else {
                assert!(s.input.is_none());
            }
            let ApplyOutcome::Committed {
                revision,
                deliveries,
                replayed: false,
                ..
            } = outcome
            else {
                panic!("unexpected suspension {outcome:?}")
            };
            assert_eq!(revision.0, before.0 + 1);
            if let Some(expected) = s.deliveries {
                assert_eq!(deliveries.len(), expected.len());
                for (d, want) in deliveries.iter().zip(expected) {
                    assert_eq!(d.channel, want.channel);
                    assert_eq!(d.payload, Value::Map(fields(scope, want.fields)));
                }
            }
        }
    }
}

fn vectors(name: &str) {
    let mut docs = BTreeMap::new();
    load(name, &mut docs);
    let mut world = World::new(docs.into_values().collect(), vec![]);
    let src = fs::read_to_string(directory(name).join("vectors.yaml")).unwrap();
    let scope = ScopeId("world".into());
    let steps = world.seed(&scope, serde_yaml::from_str(&src).unwrap(), vec![]);
    assert!(!steps.is_empty());
    world.run(&scope, steps);
}
macro_rules! cases {
    ($($name:ident),+) => {$(#[test] fn $name() {vectors(stringify!($name))})+};
}
cases!(
    time_stepped,
    time_wall,
    activities,
    cognition,
    spatial,
    inventory,
    speech,
    clothing,
    physiology,
    narrative
);
#[cfg(feature = "optional-packs")]
cases!(intimacy, building);
