use super::*;
use crate::eval::eval;
use meanwhile_blueprint::{BlueprintDoc, SlotRef};
use meanwhile_compiler::compile_pack_set;
use Value::{Bool, Int, Ref};

#[test]
fn exists_checks_one_edge_at_a_time_and_never_negates_a_truncated_scan() {
    let doc = BlueprintDoc::from_yaml(
        r#"format: meanwhile.blueprint/2
pack: {id: p, version: 1}
components:
  Link:
    target: edge
    edge_index: true
    fields: {enabled: {type: bool}, cap: {type: int}}
predicates:
  Check:
    params: {a: 'ref(node)', b: 'ref(node)', c: int}
    expr: '__mw_exists(a, b, Link, get(edge, Link.enabled) and get(edge, Link.cap) >= c and __mw_source(edge) == a and __mw_target(edge) == b)'
actions:
  Deny:
    params: {a: 'ref(node)', b: 'ref(node)', c: int}
    required_perm: write
    guards: ['not Check(a, b, c)']
    body: []
"#,
    )
    .unwrap();
    let packs = compile_pack_set(&[doc]).unwrap();
    let plan = packs.actions["p.Deny"].guards[0];
    let link = packs.comp_by_name["p.Link"];
    let mut data = Data::default();
    for key in ["a", "b", "c"] {
        data.add(node(key, META, label("ok")));
    }
    data.add(node("hidden", PRIVATE, label("no")));
    for (id, peer, enabled, cap) in [
        ("0", "hidden", true, 100),
        ("1", "b", true, 3),
        ("2", "b", false, 100),
        ("3", "c", true, 100),
        ("4", "b", true, 5),
    ] {
        let value = fields([("enabled", Bool(enabled)), ("cap", Int(cap))]);
        data.link(edge(id, "a", peer, link, value));
    }
    let working = WorkingSetOverlay::new();
    let mut auth = token();
    let run = |auth: &AuthorityToken, amount, max_scans, max_vm_ops| {
        let graph = view(&data, &packs, auth, &working, &[]).unwrap();
        let params = [Ref(node_ref("a")), Ref(node_ref("b")), Int(amount)];
        let mut meter = BudgetMeter::new(BudgetLimit {
            max_scans,
            max_vm_ops,
            ..Default::default()
        });
        let result = eval(&packs, &graph, &mut meter, plan, &params, &[], None, None);
        (result, meter)
    };
    let (early, cost) = run(&auth, 3, 1, 1000);
    assert_eq!(early, Ok(Bool(false)));
    assert_eq!(cost.scans, 1);
    assert_eq!(run(&auth, 5, 4, 1000).0, Ok(Bool(false)));
    assert_eq!(run(&auth, 6, 4, 1000).0, Ok(Bool(true)));
    for (scans, ops) in [(3, 1000), (4, cost.vm_ops)] {
        let err = run(&auth, 6, scans, ops).0.unwrap_err();
        assert_eq!(err.code, ErrorCode::BudgetExceeded);
    }
    let grant = auth.scope_grants.get_mut(&scope("a")).unwrap();
    grant.redacted_fields.insert(link, ["cap".into()].into());
    assert_eq!(
        run(&auth, 3, 4, 1000).0.unwrap_err().code,
        ErrorCode::NotFound
    );
    auth.scope_grants
        .get_mut(&scope("a"))
        .unwrap()
        .hidden_comps
        .insert(link);
    assert_eq!(run(&auth, 3, 0, 1000).0, Ok(Bool(true)));
}

#[test]
fn endpoint_identity_uses_authorized_anchor_refs_not_local_ids() {
    use ExprOp::*;
    let mut packs = packs();
    let r = Reg(0);
    for op in [EdgeSource(r, r), EdgeTarget(r, r)] {
        packs.expr_plans.push(ExprPlan {
            ops: vec![LoadSlot(r, SlotRef::Param(0)), op, Return(r)],
            fields: vec![],
            max_ops: 3,
        });
    }
    let overlays = [batch()];
    let working = WorkingSetOverlay::new();
    let mut data = Data::default();
    let auth = token();
    let args = [Ref(EntityRef::Ephemeral {
        overlay: OverlayId(1),
        id: EntityId::Edge(EdgeId("out".into())),
    })];
    for (comp, visible) in [(META, true), (PRIVATE, false)] {
        data.add(node("x", comp, label("ok")));
        let graph = view(&data, &packs, &auth, &working, &overlays).unwrap();
        let mut budget = BudgetMeter::new(BudgetLimit::default());
        for (id, endpoint) in [(0, local("x")), (1, node_ref("x"))] {
            let result = eval(&packs, &graph, &mut budget, id, &args, &[], None, None);
            if visible {
                assert_eq!(result, Ok(Ref(endpoint)));
            } else {
                assert_eq!(result.unwrap_err().code, ErrorCode::NotFound);
            }
        }
    }
}
