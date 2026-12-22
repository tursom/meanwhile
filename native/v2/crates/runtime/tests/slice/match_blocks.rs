use super::*;

fn world() -> Case {
    let c = Case::new(&["format: meanwhile.blueprint/2
pack: { id: branch, version: 1 }
components:
  Counter: { target: node, fields: { n: { type: int } } }
  Private: { target: node, fields: { route: { type: int } } }
occurrences:
  Changed: { fields: { item: 'ref(node)', value: int } }
actions:
  Choose:
    required_perm: write
    params: { item: 'ref(node)', choice: int, allow: bool }
    body:
      - { op: set_field, target: item, component: Counter, field: n, value: choice }
      - { op: random, name: first, low: '1', high: '1000000' }
      - op: match
        selector: 'get(item, Counter.n)'
        arms:
          - []
          - - { op: random, name: inner, low: '1', high: '1000000' }
            - { op: let, name: total, value: 'first + inner' }
            - { op: set_field, target: item, component: Counter, field: n, value: '0' }
            - { op: barrier, kind: must_complete, reason: confirm, fields: { total: total } }
            - { op: emit, occurrence: Changed, fields: { item: item, value: total } }
            - { op: require, expr: allow, reason: declined }
          - - { op: match, selector: 'get(item, Private.route)', arms: [[]] }
          - - { op: set_field, target: item, component: Private, field: route, value: '0' }
      - { op: random, name: last, low: '1', high: '1000000' }
      - { op: set_field, target: item, component: Counter, field: n, value: 'get(item, Counter.n) + last' }
reactions:
  - on: Changed
    body:
      - op: match
        selector: 'get(event.item, Counter.n)'
        arms:
          - - { op: set_field, target: event.item, component: Counter, field: n, value: event.value }
          - []"]);
    c.seed(vec![c.put(
        "item",
        [
            ("branch.Counter", map([("n", Int(8))])),
            ("branch.Private", map([("route", Int(0))])),
        ],
    )]);
    c
}

fn choose(c: &Case, choice: i64, allow: bool) -> ApplyRequest {
    let mut req = c.batch(
        "choose",
        vec![call(
            "branch.Choose",
            [
                ("item", node("item")),
                ("choice", Int(choice)),
                ("allow", Bool(allow)),
            ],
        )],
    );
    req.token
        .scope_grants
        .get_mut(&scope())
        .unwrap()
        .redacted_fields
        .insert(c.id("branch.Private"), ["route".into()].into());
    req
}

fn counter(c: &Case) -> Value {
    let item = c
        .snapshot()
        .read_node(&scope(), &NodeId("item".into()))
        .unwrap()
        .unwrap();
    item.components[&c.id("branch.Counter")].clone()
}

#[test]
fn resume_keeps_selected_block_locals_reaction_order_and_draw_sequence() {
    let c = world();
    for allow in [false, true] {
        let req = choose(&c, 1, allow);
        let ApplyOutcome::Suspended {
            continuation,
            barriers,
            ..
        } = c.apply(req.clone())
        else {
            panic!("selector must see the staged write")
        };
        assert_eq!(counter(&c), map([("n", Int(8))]));
        let reply = ResumeRequest {
            token: req.token.clone(),
            continuation,
            payload: ResumePayload::BarrierReplies {
                replies: [(barriers[0].task_id.clone(), Bool(true))].into(),
            },
        };
        let result = c.rt.resume_apply(&c.store, &c.packs, reply);
        if !allow {
            let err = result.unwrap_err();
            assert_eq!(err.code, ErrorCode::GuardRejected);
            assert_eq!(err.message, "declined");
            assert_eq!(c.snapshot().revision(), Revision(1));
            assert!(c.store.get_receipt("choose").unwrap().is_none());
            assert!(c
                .snapshot()
                .read_audit(&format!("barriers/{}", barriers[0].task_id))
                .unwrap()
                .is_none());
            continue;
        }
        assert!(matches!(
            result.unwrap(),
            ApplyOutcome::Committed {
                revision: Revision(2),
                ..
            }
        ));
        let receipt = c.store.get_receipt("choose").unwrap().unwrap();
        let draw = |i| meanwhile_vm::draw(&receipt.request_digest.0, &Int(i), 1, 1000000).unwrap();
        let total = draw(0) + draw(1);
        assert_eq!(barriers[0].input_slice, map([("total", Int(total))]));
        // `last` reuses the first arm-local slot, not the value of `inner`.
        assert_eq!(counter(&c), map([("n", Int(total + draw(2)))]));
        assert!(matches!(
            c.apply(req),
            ApplyOutcome::Committed { replayed: true, .. }
        ));
    }
}

#[test]
fn invalid_indexes_and_redacted_access_abort_but_an_empty_arm_continues() {
    let c = world();
    for (choice, code) in [
        (-1, ErrorCode::SchemaInvalid),
        (4, ErrorCode::SchemaInvalid),
        (i64::MAX, ErrorCode::SchemaInvalid),
        (2, ErrorCode::NotFound),
        (3, ErrorCode::Unauthorized),
    ] {
        let err =
            c.rt.apply(&c.store, &c.packs, choose(&c, choice, true))
                .unwrap_err();
        assert_eq!(err.code, code);
        assert_eq!(counter(&c), map([("n", Int(8))]));
        assert!(c.store.get_receipt("choose").unwrap().is_none());
    }
    c.apply(choose(&c, 0, true));
    let receipt = c.store.get_receipt("choose").unwrap().unwrap();
    let last = meanwhile_vm::draw(&receipt.request_digest.0, &Int(1), 1, 1000000).unwrap();
    assert_eq!(counter(&c), map([("n", Int(last))]));
}

#[test]
fn edge_iterations_dispatch_on_their_own_union_snapshot() {
    let c = Case::new(&[r#"format: meanwhile.blueprint/2
pack: { id: ledger, version: 1 }
value_types:
  Credit: { fields: { units: { type: int } } }
  Debit: { fields: { cost: { type: int } } }
value_unions:
  Change: { add: Credit, remove: Debit }
components:
  Entry:
    target: edge
    edge_index: true
    fields: { change: { type: Change }, delta: { type: int } }
actions:
  Update:
    required_perm: write
    params: { root: 'ref(node)' }
    body:
      - op: for_each_edge
        seed: root
        component: Entry
        direction: outgoing
        bind: link
        scan: 2
        limit: 2
        body:
          - { op: let, name: saved, value: 'get(link, Entry.change)' }
          - op: match
            selector: '__mw_match(saved, __mw_case(__mw_variant("add", "part")), 0, __mw_case(__mw_variant("remove", "part")), 1)'
            arms:
              - - { op: let, name: part, value: '__mw_payload(saved, "add")' }
                - { op: set_field, target: link, component: Entry, field: delta, value: part.units }
              - - { op: let, name: part, value: '__mw_payload(saved, "remove")' }
                - { op: set_field, target: link, component: Entry, field: delta, value: '0 - part.cost' }
          - { op: let, name: part, value: 'get(link, Entry.delta)' }
          - { op: require, expr: 'part != 0', reason: missing_delta }"#]);
    let entry = |key, field, n| {
        let change = map([(key, map([(field, Int(n))]))]);
        c.edge(
            key,
            "a",
            "b",
            "ledger.Entry",
            map([("change", change), ("delta", Int(0))]),
        )
    };
    c.seed(vec![
        c.put("a", []),
        c.put("b", []),
        entry("add", "units", 7),
        entry("remove", "cost", 3),
    ]);
    c.apply(c.batch("update", vec![call("ledger.Update", [("root", node("a"))])]));
    for (id, delta) in [("add", 7), ("remove", -3)] {
        let edge = c
            .snapshot()
            .read_edge(&scope(), &EdgeId(id.into()))
            .unwrap()
            .unwrap();
        let Value::Map(fields) = &edge.components[&c.id("ledger.Entry")] else {
            panic!()
        };
        assert_eq!(fields["delta"], Int(delta));
    }
}

#[test]
fn only_executed_work_is_metered_including_after_resume() {
    let c = Case::new(&["format: meanwhile.blueprint/2
pack: { id: meter, version: 1 }
actions:
  Choose:
    required_perm: write
    params: { choice: int }
    body:
      - op: match
        selector: choice
        arms:
          - []
          - - { op: barrier, kind: must_complete, reason: confirm, fields: {} }
            - { op: let, name: local, value: choice }
      - { op: yield_boundary }"]);
    let request = |choice, ops| {
        let mut req = c.batch(
            "meter",
            vec![call("meter.Choose", [("choice", Int(choice))])],
        );
        req.batch.budget.max_vm_ops = ops;
        req
    };
    // Command, match, load, return, then either the outer tail or the barrier.
    let err = c.rt.apply(&c.store, &c.packs, request(0, 4)).unwrap_err();
    assert_eq!(err.code, ErrorCode::BudgetExceeded);
    let ApplyOutcome::Suspended {
        continuation,
        barriers,
        ..
    } = c.apply(request(1, 5))
    else {
        panic!("expected barrier")
    };
    let reply = ResumeRequest {
        token: token(),
        continuation,
        payload: ResumePayload::BarrierReplies {
            replies: [(barriers[0].task_id.clone(), Bool(true))].into(),
        },
    };
    let err = c.rt.resume_apply(&c.store, &c.packs, reply).unwrap_err();
    assert_eq!(err.code, ErrorCode::BudgetExceeded);
    assert_eq!(c.snapshot().revision(), Revision(0));
    assert!(matches!(
        c.apply(request(0, 5)),
        ApplyOutcome::Committed { .. }
    ));
}
