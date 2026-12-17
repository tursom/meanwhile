use super::*;
use proptest::prelude::*;

#[test]
fn default_values_and_conservation_rollback() {
    let source = "format: meanwhile.blueprint/2
pack: { id: bank, version: 1 }
components:
  Balance:
    target: node
    fields:
      units: { type: int, min: 0 }
      note: { type: 'optional(str)', default: null }
      open: { type: bool, default: true }
actions:
  Open:
    params: { item: 'ref(node)', n: int }
    required_perm: write
    body:
      - { op: patch, target: item, component: Balance, fields: { units: n } }
  Move:
    params: { a: 'ref(node)', b: 'ref(node)', n: int }
    required_perm: write
    body:
      - { op: transfer, from: a, to: b, component: Balance, field: units, amount: n }";
    let c = Case::new(&[source]);
    c.seed(vec![c.put("a", []), c.put("b", [])]);
    let open = |name, n| call("bank.Open", [("item", node(name)), ("n", Int(n))]);
    let transfer = |n| {
        call(
            "bank.Move",
            [("a", node("a")), ("b", node("b")), ("n", Int(n))],
        )
    };
    c.apply(c.batch("open", vec![open("a", 8), open("b", 1), transfer(3)]));
    let invalid = c.batch("overdraw", vec![transfer(1), transfer(6)]);
    assert!(c.rt.apply(&c.store, &c.packs, invalid).is_err());
    for (name, units) in [("a", 5), ("b", 4)] {
        let item = c
            .snapshot()
            .read_node(&scope(), &NodeId(name.into()))
            .unwrap()
            .unwrap();
        assert_eq!(
            item.components[&c.id("bank.Balance")],
            map([
                ("units", Int(units)),
                ("note", Value::Null),
                ("open", Bool(true))
            ])
        );
    }
}
fn restricted(c: &Case, hidden: &ScopeId) -> (Value, Hash32, bool, Value) {
    let q = query("km.collab.Coverage", [("group", node("group"))]);
    let QueryOutcome::Done {
        data,
        complete: true,
        view_version,
        ..
    } = c.query(q.clone())
    else {
        panic!()
    };
    assert_eq!(
        data,
        List(vec![map([("entity", node("group")), ("score", Int(1))])])
    );
    let denied = EntityRef::Persistent {
        scope: hidden.clone(),
        id: EntityId::Node(NodeId("group".into())),
    };
    let inaccessible = |e| {
        c.rt.query(
            &c.store,
            &c.packs,
            query("km.collab.Coverage", [("group", Ref(e))]),
        )
        .unwrap_err()
    };
    assert_eq!(inaccessible(denied), inaccessible(node_ref("absent")));
    let QueryOutcome::Done {
        data: page,
        complete,
        ..
    } = c.query(query("km.collab.Page", []))
    else {
        panic!()
    };
    assert_eq!(page, List(vec![node("before")]));
    assert!(!complete);
    (data, view_version, complete, page)
}
proptest! {
    #![proptest_config(ProptestConfig::with_cases(32))]
    #[test]
    fn s09_hidden_team_mutations_cannot_change_statistics_or_pagination(n in 1..80usize,bytes in 1..4096usize,keep in any::<bool>()){
        let c=km::decisions();
        c.seed(vec![c.put("group",[]),c.put("member",[]),c.edge("link","group","member","km.collab.Receipt",map([]))]);
        let hidden=ScopeId("hidden".into());
        let before=restricted(&c,&hidden);
        let mut add=vec![];let mut del=vec![];
        let root=NodeId("group".into());
        let put=|id:NodeId,gen|PatchOp::PutNode{scope:hidden.clone(),node:Node{id,generation:Generation(gen),components:BTreeMap::from([(c.id("km.api.Summary"),map([("title",text("hidden")),("body",text(&"x".repeat(bytes)))]))])}};
        add.push(put(root.clone(),1));
        for i in 0..n{
            let id=NodeId(i.to_string());let edge_id=EdgeId(i.to_string());
            add.push(put(id.clone(),1));
            add.push(PatchOp::PutEdge{scope:hidden.clone(),edge:Edge{id:edge_id.clone(),src:root.clone(),dst:id.clone(),generation:Generation(1),components:BTreeMap::from([(c.id("km.collab.Receipt"),map([]))])}});
            if keep && i%2==0{del.push(put(id,2))}else{
                del.push(PatchOp::DeleteEdge{scope:hidden.clone(),id:edge_id});del.push(PatchOp::DeleteNode{scope:hidden.clone(),id});
            }
        }
        c.seed(add);prop_assert_eq!(restricted(&c,&hidden),before.clone());
        c.seed(del);prop_assert_eq!(restricted(&c,&hidden),before);
    }
}
#[test]
fn bridge_requires_both_scopes_and_projects_only_whitelisted_fields() {
    let doc = "format: meanwhile.blueprint/2
pack: { id: test, version: 1 }
occurrences:
  Notice: { fields: { title: str, internal: str } }
actions:
  Post:
    params: { title: str, internal: str }
    required_perm: write
    body:
      - { op: emit, occurrence: Notice, fields: { title: title, internal: internal } }
reactions:
  - on: Notice
    body:
      - { op: bridge, bridge: send, fields: { title: event.title, internal: event.internal } }";
    let target = ScopeId("other".into());
    let c = Case::with_bridges(
        &[doc],
        vec![BridgeSpec {
            id: "send".into(),
            channel: "news".into(),
            from_scope: scope(),
            to_scope: target.clone(),
            allowed_fields: ["title".into()].into(),
        }],
    );
    let mut req = c.batch(
        "notice",
        vec![call(
            "test.Post",
            [("title", text("public")), ("internal", text("secret"))],
        )],
    );
    assert_eq!(
        c.rt.apply(&c.store, &c.packs, req.clone())
            .unwrap_err()
            .code,
        ErrorCode::Unauthorized
    );
    req.token.scope_grants.insert(
        target.clone(),
        ScopeGrant {
            perms: [ActionPerm::Write].into(),
            ..Default::default()
        },
    );
    let ApplyOutcome::Committed { deliveries, .. } = c.apply(req) else {
        panic!()
    };
    assert!(deliveries.is_empty());
    let inbox = c.snapshot().read_inbox(&target, 0, 10).unwrap();
    assert_eq!(inbox[0].payload, map([("title", text("public"))]));
    assert!(c
        .snapshot()
        .read_audit(&format!("provenance/{}", inbox[0].provenance_occ_id))
        .unwrap()
        .is_some());
}
