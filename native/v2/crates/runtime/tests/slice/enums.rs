use super::*;

const BASE: &str = "format: meanwhile.blueprint/2
pack: {id: test.base, version: 1}
enums:
  Status: {open: true, values: [ready]}
components:
  Item:
    target: node
    fields: {state: {type: Status}, initial: {type: Status, default: ready}}
  Hint:
    target: node
    ephemeral: true
    fields: {states: {type: 'list(optional(Status))'}}
actions:
  Set:
    params: {item: 'ref(node)', state: Status}
    required_perm: write
    body:
      - {op: set_field, target: item, component: Item, field: state, value: state}
  Copy:
    params: {item: 'ref(node)', source: 'ref(node)'}
    required_perm: write
    body:
      - {op: set_field, target: item, component: Item, field: state, value: 'get(source, Item.state)'}
views:
  Echo:
    params: {states: 'optional(list(optional(Status)))'}
    body:
      - {op: project, fields: {states: states}}";

const EXT: &str = "format: meanwhile.blueprint/2
pack: {id: test.extra, version: 1}
requires: [{id: test.base, version: 1}]
extend_enums:
  test.base.Status: {values: [paused]}";

#[test]
fn enum_params_and_overlays_use_the_locked_merged_members() {
    let c = Case::new(&[BASE, EXT]);
    let echo = |states| query("test.base.Echo", [("states", states)]);
    let valid = List(vec![Value::Null, text("ready"), text("paused")]);
    for states in [Value::Null, List(vec![]), valid.clone()] {
        assert_eq!(
            c.data(echo(states.clone())),
            List(vec![map([("states", states)])])
        );
    }
    let mounted = |states| {
        let mut req = echo(Value::Null);
        req.overlays.push(EphemeralBatch {
            overlay_id: OverlayId(1),
            authority_scope: scope(),
            nodes: vec![Node {
                id: NodeId("hint".into()),
                generation: Generation(1),
                components: BTreeMap::from([(c.id("test.base.Hint"), map([("states", states)]))]),
            }],
            edges: vec![],
            anchor_edges: vec![],
        });
        req
    };
    c.data(mounted(valid));
    for bad in [text("PAUSED"), text("unknown"), Int(1)] {
        let states = List(vec![text("ready"), Value::Null, bad]);
        for req in [echo(states.clone()), mounted(states)] {
            assert_eq!(
                c.rt.query(&c.store, &c.packs, req).unwrap_err().code,
                ErrorCode::SchemaInvalid
            );
        }
    }
}

#[test]
fn enum_writes_validate_parameters_and_computed_fields_before_publication() {
    // A store cannot encode an unknown name. Give the source a real code,
    // then simulate a malformed computed value by narrowing the runtime table.
    let mut c = Case::new(&[BASE, &EXT.replace("[paused]", "[paused, bad]")]);
    c.seed(vec![
        c.put("a", []),
        c.put(
            "b",
            [(
                "test.base.Item",
                map([("state", text("bad")), ("initial", text("ready"))]),
            )],
        ),
    ]);
    assert!(Arc::make_mut(&mut c.packs)
        .enums
        .get_mut("test.base.Status")
        .unwrap()
        .values
        .remove("bad"));
    let set = |state| {
        call(
            "test.base.Set",
            [("item", node("a")), ("state", text(state))],
        )
    };
    let copy = call(
        "test.base.Copy",
        [("item", node("a")), ("source", node("b"))],
    );
    for invalid in [set("bad"), copy] {
        let mut req = c.batch("set", vec![set("ready"), invalid]);
        for preview in [true, false] {
            req.batch.preview = preview;
            assert_eq!(
                c.rt.apply(&c.store, &c.packs, req.clone())
                    .unwrap_err()
                    .code,
                ErrorCode::SchemaInvalid
            );
            assert_eq!(c.snapshot().revision(), Revision(1));
            assert!(c.store.get_receipt("set").unwrap().is_none());
        }
    }
    c.apply(c.batch("set", vec![set("paused")]));
    let stored = c
        .snapshot()
        .read_node(&scope(), &NodeId("a".into()))
        .unwrap()
        .unwrap();
    assert_eq!(
        stored.components[&c.id("test.base.Item")],
        map([("state", text("paused")), ("initial", text("ready"))])
    );
}
