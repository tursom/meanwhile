use super::*;
use crate::{OperatorRegistry, PlanCache};
use meanwhile_blueprint::BlueprintDoc;
use meanwhile_store::{MemoryBackend, WorldStore};
use std::sync::Arc;

#[test]
fn match_affordance_preserves_permission_and_only_reports_unconditional_bounds() {
    let doc = BlueprintDoc::from_yaml(
        "format: meanwhile.blueprint/2
pack: { id: guide, version: 1 }
components:
  Limits:
    target: node
    fields:
      small: { type: int, min: 1, max: 5 }
      large: { type: int, min: 10, max: 20 }
      floor: { type: int, min: 2 }
actions:
  Assign:
    required_perm: author
    guide: { alias: assign }
    params: { item: 'ref(node)', amount: int, extra: int }
    body:
      - op: match
        selector: '__mw_match(get(item, Limits.small) > 2, __mw_case(true), 0, __mw_case(false), 1)'
        arms:
          - - { op: patch, target: item, component: Limits, fields: { small: amount, large: extra } }
          - - { op: set_field, target: item, component: Limits, field: large, value: amount }
            - op: match
              selector: extra
              arms:
                - []
                - - { op: patch, target: item, component: Limits, fields: { small: extra } }
      - { op: set_field, target: item, component: Limits, field: floor, value: amount }",
    )
    .unwrap();
    let cache = Arc::new(PlanCache::new(1));
    let packs = cache.get_or_compile(&[doc]).unwrap();
    let engine = RuntimeEngine::new(cache, OperatorRegistry::with_builtins());
    let store = MemoryBackend::new(&packs, vec![]);
    let snapshot = store.open_snapshot("main", None).unwrap();
    let grant = ScopeGrant {
        perms: [ActionPerm::Read, ActionPerm::Write].into(),
        ..Default::default()
    };
    let req = AffordanceEvalRequest {
        token: AuthorityToken {
            principal: "tester".into(),
            purpose: Purpose::UserQuery,
            auth_epoch: 1,
            scope_grants: [(ScopeId("local".into()), grant)].into(),
        },
        default_scope: None,
        focus: BTreeMap::new(),
        op: "assign".into(),
        budget: BudgetLimit {
            max_vm_ops: 0,
            ..Default::default()
        },
    };
    let result = engine
        .eval_affordance(snapshot.as_ref(), &packs, &[], req)
        .unwrap();
    assert!(result.available);
    let info = result.info.unwrap();
    assert_eq!(info.required_perm, ActionPerm::Author);
    assert!(info.confirm_required && !info.perm_ready);
    let bounds = |name| {
        let param = result.params.iter().find(|p| p.name == name).unwrap();
        (param.min, param.max)
    };
    assert_eq!(bounds("amount"), (Some(2), Some(20)));
    assert_eq!(bounds("extra"), (None, None));
}
