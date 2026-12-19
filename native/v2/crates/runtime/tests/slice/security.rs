use super::*;
use proptest::prelude::*;

#[test]
fn restricted_edits_preserve_unedited_refs_without_disclosing_them() {
    let c = Case::new(&["format: meanwhile.blueprint/2
pack: { id: refs, version: 1 }
components:
  Data:
    target: node
    fields:
      n: { type: int }
      links: { type: 'list(ref(node))' }
indexes:
  by_links: { target: Data, order_by: [links, n, entity_id] }
actions:
  Init:
    params: { item: 'ref(node)', links: 'list(ref(node))' }
    required_perm: write
    body:
      - { op: patch, target: item, component: Data, fields: { n: '1', links: links } }
  Edit:
    params: { item: 'ref(node)' }
    required_perm: write
    body:
      - { op: set_field, target: item, component: Data, field: n, value: '42' }
      - op: barrier
        kind: ready
        reason: inspect
        fields: { n: 'get(item, Data.n)', links: 'get(item, Data.links)' }
views:
  Read:
    params: { item: 'ref(node)' }
    body:
      - { op: project, fields: { n: 'get(item, Data.n)', links: 'get(item, Data.links)' } }"]);
    let hidden = ScopeId("hidden".into());
    let secret = Ref(EntityRef::Persistent {
        scope: hidden.clone(),
        id: EntityId::Node(NodeId("b".into())),
    });
    c.seed(vec![
        c.put("a", []),
        c.put("v", []),
        PatchOp::PutNode {
            scope: hidden.clone(),
            node: Node {
                id: NodeId("b".into()),
                generation: Generation(1),
                components: BTreeMap::new(),
            },
        },
    ]);
    let mut full = token();
    full.scope_grants
        .insert(hidden, full.scope_grants[&scope()].clone());
    let links = List(vec![
        secret.clone(),
        node("v"),
        secret.clone(),
        node("a"),
        secret,
    ]);
    let mut init = c.batch(
        "init",
        vec![call(
            "refs.Init",
            [("item", node("a")), ("links", links.clone())],
        )],
    );
    init.token = full.clone();
    c.apply(init);

    let visible = map([("n", Int(42)), ("links", List(vec![node("v"), node("a")]))]);
    let mut edit = c.batch("edit", vec![call("refs.Edit", [("item", node("a"))])]);
    edit.batch.budget.max_bytes = visible.canonical_bytes().len();
    for replay in [false, true] {
        let ApplyOutcome::Committed {
            view_data: Value::Map(replies),
            replayed,
            ..
        } = c.apply(edit.clone())
        else {
            panic!("expected a ready barrier reply")
        };
        assert_eq!(replayed, replay);
        assert_eq!(replies.values().collect::<Vec<_>>(), [&visible]);
    }
    let c = reopen(c);
    let mut read = query("refs.Read", [("item", node("a"))]);
    assert_eq!(c.data(read.clone()), List(vec![visible]));
    read.token = full;
    assert_eq!(
        c.data(read.clone()),
        List(vec![map([("n", Int(42)), ("links", links.clone())])])
    );
    let hits = c
        .snapshot()
        .read_ordered_entries(&scope(), "refs.by_links", &[])
        .unwrap();
    assert_eq!(hits.len(), 1);
    assert_eq!(hits[0].sort_key, [links, Int(42)]);

    // An explicit replacement must supersede the stored list, even if the
    // next command in the same batch only edits n.
    let replace = call("refs.Init", [("item", node("a")), ("links", List(vec![]))]);
    c.apply(c.batch(
        "replace",
        vec![replace, call("refs.Edit", [("item", node("a"))])],
    ));
    assert_eq!(
        c.data(read),
        List(vec![map([("n", Int(42)), ("links", List(vec![]))])])
    );
}

#[test]
fn hidden_edge_field_survives_patch_without_scheduling_a_hidden_key() {
    let c = Case::new(&["format: meanwhile.blueprint/2
pack: { id: timer, version: 1 }
components:
  Clock: { target: node, fields: { now: { type: int } } }
  Private: { target: node }
  Alarm:
    target: edge
    fields: { clock: { type: 'ref(node)' }, at: { type: int }, owner: { type: 'ref(node)' } }
indexes:
  due: { target: Alarm, order_by: [clock, at, owner, entity_id] }
actions:
  Advance:
    params: { clock: 'ref(node)', alarm: 'ref(edge)' }
    required_perm: write
    body:
      - { op: patch, target: alarm, component: Alarm, fields: { at: '3' } }
      - op: step_loop
        clock: clock
        component: Clock
        field: now
        target: '5'
        index: due
        max_steps: 2
        body:
          - { op: guard, expr: 'not checkpoint' }"]);
    let alarm = |at| {
        map([
            ("clock", node("t")),
            ("at", Int(at)),
            ("owner", node("owner")),
        ])
    };
    c.seed(vec![
        c.put("t", [("timer.Clock", map([("now", Int(0))]))]),
        c.put("task", []),
        c.put("owner", [("timer.Private", map([]))]),
        c.edge("a", "t", "task", "timer.Alarm", alarm(1)),
    ]);
    let advance = call(
        "timer.Advance",
        [("clock", node("t")), ("alarm", Ref(edge_ref("a")))],
    );
    let mut req = c.batch("advance", vec![advance]);
    req.token
        .scope_grants
        .get_mut(&scope())
        .unwrap()
        .hidden_comps
        .insert(c.id("timer.Private"));
    c.apply(req);
    let edge = c
        .snapshot()
        .read_edge(&scope(), &EdgeId("a".into()))
        .unwrap()
        .unwrap();
    assert_eq!(edge.components[&c.id("timer.Alarm")], alarm(3));
}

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

#[test]
fn float_transfers_check_type_bounds_and_precision_and_persist_ordered_keys() {
    let c = Case::new(&["format: meanwhile.blueprint/2
pack: { id: bank, version: 1 }
components:
  Balance:
    target: node
    fields: { units: { type: float, min: 0, max: 10 } }
indexes:
  balances: { target: Balance, order_by: [units, entity_id] }
actions:
  Move:
    params: { a: 'ref(node)', b: 'ref(node)', n: float }
    required_perm: write
    body:
      - { op: transfer, from: a, to: b, component: Balance, field: units, amount: n }"]);
    let float = |v| Value::Float(FiniteF64::new(v).unwrap());
    let balance = |v| map([("units", float(v))]);
    c.seed(vec![
        c.put("a", [("bank.Balance", balance(9.5))]),
        c.put("b", [("bank.Balance", balance(1.0))]),
    ]);
    let transfer = |n| call("bank.Move", [("a", node("a")), ("b", node("b")), ("n", n)]);
    for bad in [Int(1), float(-0.5), float(9.25), float(1e-30)] {
        let req = c.batch("invalid", vec![transfer(bad)]);
        assert!(c.rt.apply(&c.store, &c.packs, req).is_err());
    }
    c.apply(c.batch("move", vec![transfer(float(0.25))]));
    let c = reopen(c);
    let rows = c
        .snapshot()
        .read_ordered_entries(&scope(), "bank.balances", &[])
        .unwrap();
    assert_eq!(
        rows,
        [
            IndexHit {
                entity: node_ref("b"),
                sort_key: vec![float(1.25)]
            },
            IndexHit {
                entity: node_ref("a"),
                sort_key: vec![float(9.25)]
            },
        ]
    );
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
