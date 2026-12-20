use super::*;
use meanwhile_compiler::PlanCache;
use meanwhile_runtime::*;
use meanwhile_store::{MemoryBackend, WorldStore};
use ActionPerm::{Read, SystemSync, Write};

pub(super) fn scope() -> ScopeId {
    ScopeId("visible".into())
}

fn token(purpose: Purpose, perms: impl IntoIterator<Item = ActionPerm>) -> AuthorityToken {
    AuthorityToken {
        principal: "test".into(),
        purpose,
        auth_epoch: 3,
        scope_grants: BTreeMap::from([(
            scope(),
            ScopeGrant {
                perms: perms.into_iter().collect(),
                ..Default::default()
            },
        )]),
    }
}

pub(super) struct World<'a> {
    rt: RuntimeEngine,
    store: MemoryBackend,
    pub plan: &'a CompiledPackSet,
}

impl<'a> World<'a> {
    // A MemoryBackend clone would share writes between siblings.
    pub fn replay(plan: &'a CompiledPackSet, path: &[Step]) -> Result<Self, String> {
        let world = Self {
            rt: RuntimeEngine::new(
                Arc::new(PlanCache::new(1)),
                OperatorRegistry::with_builtins(),
            ),
            store: MemoryBackend::new(plan, vec![]),
            plan,
        };
        let seed = (
            Write,
            CommandCall {
                scope: scope(),
                action: "demo.seed.Initialize".into(),
                args: BTreeMap::new(),
            },
        );
        for step in std::iter::once(&seed).chain(path) {
            if !world.execute(step)? {
                return Err(format!("replay rejected: {step:?}"));
            }
        }
        Ok(world)
    }

    pub fn graph(&self) -> Result<Graph, String> {
        let mut graph = Graph::new();
        self.store
            .open_snapshot("main", None)
            .map_err(|e| e.to_string())?
            .visit_scope_entities(&scope(), &mut |id, components, _| {
                graph.insert(id.clone(), components.clone());
                Ok(())
            })
            .map_err(|e| e.to_string())?;
        Ok(graph)
    }

    pub fn execute(&self, (perm, command): &Step) -> Result<bool, String> {
        let rev = self
            .store
            .open_snapshot("main", None)
            .map_err(|e| e.to_string())?
            .revision();
        let purpose = if *perm == SystemSync {
            Purpose::BackgroundSync
        } else {
            Purpose::UserWrite
        };
        let request = ApplyRequest {
            branch: "main".into(),
            expected_rev: rev,
            token: token(purpose, [Read, Write, *perm]),
            batch: CommandBatch {
                request_id: format!("step-{}", rev.0),
                commands: vec![command.clone()],
                overlays: vec![],
                budget: BudgetLimit::default(),
                preview: false,
            },
        };
        match self.rt.apply(&self.store, self.plan, request) {
            Ok(ApplyOutcome::Committed {
                replayed: false, ..
            }) => Ok(true),
            Err(e) if e.code == ErrorCode::GuardRejected => Ok(false),
            other => Err(format!("{}: unexpected outcome {other:?}", command.action)),
        }
    }

    pub fn rows(&self, view: &str, param: &str, entity: &EntityRef) -> Result<Vec<Value>, String> {
        let request = QueryRequest {
            branch: "main".into(),
            at: None,
            token: token(Purpose::UserQuery, [Read]),
            query: view.into(),
            params: BTreeMap::from([(param.into(), Value::Ref(entity.clone()))]),
            overlays: vec![],
            budget: BudgetLimit::default(),
        };
        match self.rt.query(&self.store, self.plan, request) {
            Ok(QueryOutcome::Done {
                complete: true,
                degraded: None,
                data: Value::List(rows),
                ..
            }) => Ok(rows),
            other => Err(format!("{view}: incomplete or invalid query {other:?}")),
        }
    }
}
