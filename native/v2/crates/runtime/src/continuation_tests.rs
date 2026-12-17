use super::*;
use meanwhile_blueprint::BlueprintDoc;
use meanwhile_store::MemoryBackend;

fn fixture() -> (
    RuntimeEngine,
    MemoryBackend,
    Arc<CompiledPackSet>,
    ApplyRequest,
) {
    let doc = BlueprintDoc::from_yaml(
        "format: meanwhile.blueprint/2
pack: { id: test, version: 1 }
actions:
  Ask:
    required_perm: write
    body:
      - { op: barrier, kind: must_complete, reason: check, fields: {} }",
    )
    .unwrap();
    let cache = Arc::new(PlanCache::new(1));
    let packs = cache.get_or_compile(&[doc]).unwrap();
    let scope = ScopeId("s".into());
    let grant = ScopeGrant {
        perms: [ActionPerm::Read, ActionPerm::Write].into(),
        ..Default::default()
    };
    let request = ApplyRequest {
        branch: "main".into(),
        expected_rev: Revision(0),
        token: AuthorityToken {
            principal: "p".into(),
            purpose: Purpose::UserWrite,
            auth_epoch: 1,
            scope_grants: BTreeMap::from([(scope.clone(), grant)]),
        },
        batch: CommandBatch {
            request_id: "ask".into(),
            commands: vec![CommandCall {
                action: "test.Ask".into(),
                scope,
                args: BTreeMap::new(),
            }],
            overlays: vec![],
            budget: Default::default(),
            preview: false,
        },
    };
    (
        RuntimeEngine::new(cache, OperatorRegistry::with_builtins()),
        MemoryBackend::new(&packs, vec![]),
        packs,
        request,
    )
}

#[test]
fn rejected_replies_leave_one_unmodified_transaction_for_retry() {
    let (rt, db, packs, req) = fixture();
    let ApplyOutcome::Suspended {
        continuation,
        barriers,
        ..
    } = rt.apply(&db, &packs, req.clone()).unwrap()
    else {
        panic!()
    };
    let task = barriers[0].task_id.clone();
    let reply = |replies| ResumeRequest {
        token: req.token.clone(),
        continuation: continuation.clone(),
        payload: ResumePayload::BarrierReplies { replies },
    };
    let yes = Value::Bool(true);
    let ephemeral = Value::Ref(EntityRef::Ephemeral {
        overlay: OverlayId(1),
        id: EntityId::Node(NodeId("x".into())),
    });
    for replies in [
        BTreeMap::new(),
        BTreeMap::from([("wrong".into(), yes.clone())]),
        BTreeMap::from([(task.clone(), yes.clone()), ("extra".into(), yes.clone())]),
        BTreeMap::from([(task.clone(), Value::Null)]),
        BTreeMap::from([(task.clone(), Value::List(vec![ephemeral]))]),
    ] {
        let error = rt.resume_apply(&db, &packs, reply(replies)).unwrap_err();
        assert_eq!(error.code, ErrorCode::InvalidContinuation);
        assert_eq!(rt.continuations.lock().unwrap().entries.len(), 1);
        assert!(db.get_receipt("ask").unwrap().is_none());
    }
    let correct = reply(BTreeMap::from([(task.clone(), yes.clone())]));
    let result = rt.resume_apply(&db, &packs, correct.clone()).unwrap();
    let ApplyOutcome::Committed {
        revision,
        view_data,
        ..
    } = result
    else {
        panic!()
    };
    assert_eq!(revision, Revision(1));
    assert_eq!(view_data, Value::Map(BTreeMap::from([(task, yes)])));
    assert!(rt.continuations.lock().unwrap().entries.is_empty());
    assert_eq!(
        rt.resume_apply(&db, &packs, correct).unwrap_err().code,
        ErrorCode::InvalidContinuation
    );
}

#[test]
fn revocation_and_budget_exhaustion_retire_the_slot() {
    let (rt, db, packs, mut req) = fixture();
    req.batch.budget.max_bytes = 0;
    for (epoch, expected) in [
        (2, ErrorCode::AuthEpochExpired),
        (1, ErrorCode::BudgetExceeded),
    ] {
        let ApplyOutcome::Suspended {
            continuation,
            barriers,
            ..
        } = rt.apply(&db, &packs, req.clone()).unwrap()
        else {
            panic!()
        };
        let reply = ResumeRequest {
            token: AuthorityToken {
                auth_epoch: epoch,
                ..req.token.clone()
            },
            continuation,
            payload: ResumePayload::BarrierReplies {
                replies: BTreeMap::from([(barriers[0].task_id.clone(), Value::Bool(true))]),
            },
        };
        assert_eq!(
            rt.resume_apply(&db, &packs, reply).unwrap_err().code,
            expected
        );
        assert!(rt.continuations.lock().unwrap().entries.is_empty());
        assert!(db.get_receipt("ask").unwrap().is_none());
    }
}
