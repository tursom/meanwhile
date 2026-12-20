#![forbid(unsafe_code)]

use meanwhile_blueprint::{
    ActionStmt::*, BlueprintDoc, CompiledPackSet, ExprOp, ExprPlanId, SlotRef,
};
use meanwhile_compiler::compile_pack_set;
use meanwhile_model::{ErrorCode::*, KernelError};

const ACTION: &str = r#"format: meanwhile.blueprint/2
pack: {id: p, version: 1}
components:
  N:
    target: node
    fields:
      name: {type: str}
      note: {type: 'optional(str)', default: null}
  E: {target: edge, fields: {owner: {type: 'ref(node)'}, weight: {type: int, default: 1}}}
  Tag: {target: any}
actions:
  Build:
    params: {root: 'ref(node)', key: str}
    required_perm: write
    body:
      - {op: create_node, id: "'bare'"}
      - op: create_node
        id: key
        bind: child
        components: {N: {name: key}, Tag: {}}
      - op: create_edge
        id: "'link'"
        bind: arc
        from: root
        to: child
        components: {p.E: {owner: child}, Tag: {}}
      - {op: delete_edge, target: arc}
      - {op: delete_node, target: child}
"#;

fn parse(src: &str) -> BlueprintDoc {
    BlueprintDoc::from_yaml(src).unwrap()
}

fn reject(src: &str, old: &str, new: &str) -> KernelError {
    assert!(src.contains(old));
    compile_pack_set(&[parse(&src.replace(old, new))])
        .expect_err(new)
        .remove(0)
}

fn slot(plan: &CompiledPackSet, expr: ExprPlanId) -> SlotRef {
    let [ExprOp::LoadSlot(_, slot), ExprOp::Return(_)] =
        plan.expr_plans[expr as usize].ops.as_slice()
    else {
        panic!("expected a single slot read for expression {expr}")
    };
    *slot
}

#[test]
fn creation_and_deletion_use_typed_slots_and_resolved_components() {
    let bytes = parse(ACTION).canonical_bytes();
    let doc = BlueprintDoc::from_json(std::str::from_utf8(&bytes).unwrap()).unwrap();
    assert_eq!(doc.canonical_bytes(), bytes);
    let plan = compile_pack_set(&[doc]).unwrap();
    let action = &plan.actions["p.Build"];
    assert_eq!(action.params.len(), 2);
    let [CreateNode {
        bind: None,
        components: bare,
        ..
    }, CreateNode {
        id,
        bind: Some(child),
        components: nodes,
    }, CreateEdge {
        bind: Some(arc),
        from,
        to,
        components: edges,
        ..
    }, DeleteEdge { target: edge }, DeleteNode { target: node }] = action.body.as_slice()
    else {
        panic!()
    };
    assert!(bare.is_empty());
    assert_eq!((child.as_str(), arc.as_str()), ("child", "arc"));
    let n = &nodes[&plan.comp_by_name["p.N"]];
    let e = &edges[&plan.comp_by_name["p.E"]];
    assert_eq!((n.len(), e.len()), (1, 1)); // defaults are filled at attachment
    let tag = plan.comp_by_name["p.Tag"];
    assert!(nodes[&tag].is_empty() && edges[&tag].is_empty());
    for expr in [*id, n["name"]] {
        assert!(matches!(slot(&plan, expr), SlotRef::Param(0)));
    }
    assert!(matches!(slot(&plan, *from), SlotRef::Param(1)));
    for expr in [*to, e["owner"], *node] {
        assert!(matches!(slot(&plan, expr), SlotRef::Param(2)));
    }
    assert!(matches!(slot(&plan, *edge), SlotRef::Param(3)));
    assert_eq!(
        plan.source_map[&e["owner"]].rule,
        "actions.Build.body.2.components.p.E.owner"
    );
}

#[test]
fn creation_checks_schema_and_expression_types() {
    for (old, new, path) in [
        ("id: key", "id: root", "1.id"),
        ("id: \"'link'\"", "id: '42'", "2.id"),
        ("from: root", "from: key", "2.from"),
        ("to: child", "to: edge", "2.to"),
        ("target: arc", "target: child", "3.target"),
        ("target: child", "target: arc", "4.target"),
        ("name: key", "name: root", "1.components.N.name"),
        ("owner: child", "owner: edge", "2.components.p.E.owner"),
        (
            "owner: child",
            "owner: child, weight: key",
            "2.components.p.E.weight",
        ),
        ("N: {name: key}", "E: {owner: root}", "1.components.E"),
        ("p.E: {owner: child}", "N: {name: key}", "2.components.N"),
    ] {
        let err = reject(ACTION, old, new);
        assert_eq!(err.code, CompileError, "{new}");
        assert_eq!(err.span.unwrap().rule, format!("actions.Build.body.{path}"));
    }
    for (old, new) in [
        ("p.E: {owner: child}, Tag: {}", ""),
        ("name: key", ""),
        ("owner: child", ""),
        (", default: null", ""),
        ("name: key", "name: key, typo: key"),
        ("Tag: {}", "Missing: {}"),
        ("Tag: {}", "Tag: {}, p.Tag: {}"),
        (
            "p.E: {owner: child}",
            "p.E: {owner: child}, E: {owner: root}",
        ),
        ("required_perm: write", "required_perm: read"),
    ] {
        assert_eq!(reject(ACTION, old, new).code, SchemaInvalid, "{new}");
    }
}

#[test]
fn bindings_are_fresh_names_and_only_visible_after_creation() {
    for name in [
        "", "a.b", "bad-name", "3x", "true", "not", "node", "edge", "self", "acc", "root", "child",
    ] {
        let err = reject(ACTION, "bind: arc", &format!("bind: '{name}'"));
        assert_eq!(err.code, SchemaInvalid, "{name}");
        assert_eq!(err.span.unwrap().rule, "actions.Build.body.2.bind");
    }
    for (old, new) in [
        ("name: key", "name: 'get(child, N.name)'"),
        ("owner: child", "owner: 'get(arc, E.owner)'"),
        ("id: key", "id: 'get(arc, E.owner)'"),
    ] {
        let err = reject(ACTION, old, new);
        assert!(err.message.contains("unknown slot"), "{err:?}");
    }
}

const REACTION: &str = r#"format: meanwhile.blueprint/2
pack: {id: p, version: 1}
components:
  Clock: {target: node, fields: {clock: {type: 'ref(node)'}, n: {type: int}}}
  Mark: {target: node}
  Tag: {target: any}
indexes: {I: {target: Clock, order_by: [clock, n]}}
occurrences: {Start: {fields: {key: str}}}
reactions:
  - on: Start
    body:
      - {op: create_node, id: event.key, bind: outer}
      - op: for_each
        seed: outer
        graph: {op: neighbors, direction: outgoing, limit: 2}
        limit: 2
        body:
          - {op: create_edge, id: event.key, from: outer, to: node, bind: inner, components: {Tag: {}}}
          - op: step_loop
            index: I
            clock: outer
            target: '5'
            component: Clock
            field: n
            max_steps: 2
            body:
              - {op: create_node, id: event.key, bind: leaf, components: {Clock: {clock: outer, n: end}, Mark: {}}}
              - {op: delete_node, target: leaf}
              - {op: delete_edge, target: inner}
      - {op: create_node, id: event.key, bind: after}
      - {op: delete_node, target: after}
"#;

#[test]
fn nested_slots_follow_runtime_params_and_do_not_escape() {
    let plan = compile_pack_set(&[parse(REACTION)]).unwrap();
    let body = &plan.reactions_by_occ["p.Start"][0].body;
    let ForEach {
        seed, body: inner, ..
    } = &body[1]
    else {
        panic!()
    };
    let StepLoop { body: step, .. } = &inner[1] else {
        panic!()
    };
    let [CreateNode { id, components, .. }, DeleteNode { target: leaf }, DeleteEdge { target: arc }] =
        step.as_slice()
    else {
        panic!()
    };
    let DeleteNode { target: after } = body[3] else {
        panic!()
    };
    let clock = &components[&plan.comp_by_name["p.Clock"]];
    assert!(matches!(slot(&plan, *id), SlotRef::EventField(0)));
    assert!(matches!(slot(&plan, *seed), SlotRef::Param(0)));
    assert!(matches!(slot(&plan, clock["clock"]), SlotRef::Param(0)));
    assert!(matches!(slot(&plan, *arc), SlotRef::Param(1)));
    assert!(matches!(slot(&plan, clock["n"]), SlotRef::Local(3)));
    assert!(matches!(slot(&plan, *leaf), SlotRef::Param(5)));
    assert!(matches!(slot(&plan, after), SlotRef::Param(1)));
    assert_eq!(
        reject(REACTION, "bind: leaf", "bind: outer").code,
        SchemaInvalid
    );
    assert_eq!(
        reject(REACTION, "bind: leaf", "bind: end").code,
        SchemaInvalid
    );
    assert_eq!(
        reject(REACTION, "target: after", "target: leaf").code,
        CompileError
    );
    assert_eq!(
        reject(
            REACTION,
            "delete_node, target: after",
            "delete_edge, target: inner"
        )
        .code,
        CompileError
    );
}

#[test]
fn access_pass_checks_nested_creation_before_lowering() {
    let src = REACTION.replace("id: event.key", "id: unknown");
    for component in ["Tag", "Mark"] {
        let err = reject(
            &src,
            &format!("{component}: {{target:"),
            &format!("{component}: {{ephemeral: true, target:"),
        );
        assert_eq!(err.code, EphemeralWriteForbidden);
        assert!(err
            .span
            .unwrap()
            .rule
            .ends_with(&format!(".components.{component}")));
    }
}

#[test]
fn mw_locals_are_fresh_typed_and_lexical_even_in_inlined_actions() {
    use meanwhile_blueprint::mw;
    use meanwhile_compiler::compile_mw;
    let source = r#"
        pack p @1
        component Box on node { n: int }
        component Link on edge indexed { n: int }
        action Bump() on Box requires write {
            let n = self:Box.n + 1
            set self:Box.n = n
            for arc in self -> Link scan 4 limit 3 {
                let next = n + arc:Link.n
                set arc:Link.n = next
            }
        }
        action Twice(root: node, n: int) requires write {
            call root:Box.Bump()
            call root:Box.Bump()
            check n > 0
        }
        event E(root: node)
        on E {
            let root = event.root
            let n = root:Box.n
            set root:Box.n = n
        }
    "#;
    assert!(mw::parse(&source.replace("check n > 0", "check __mw_local1 > 0")).is_err());
    let plan = compile_mw(&[mw::parse(source).unwrap()]).unwrap();
    let twice = &plan.actions["p.Twice"].body;
    for (offset, index) in [(0, 2), (4, 3)] {
        let SetField { value, .. } = twice[offset + 2] else {
            panic!()
        };
        assert!(matches!(slot(&plan, value), SlotRef::Param(i) if i == index));
        let ForEachEdge { body, .. } = &twice[offset + 3] else {
            panic!()
        };
        let SetField { target, value, .. } = body[1] else {
            panic!()
        };
        assert!(matches!(slot(&plan, target), SlotRef::Param(i) if i == index + 1));
        assert!(matches!(slot(&plan, value), SlotRef::Param(i) if i == index + 2));
    }
    let reaction = &plan.reactions_by_occ["p.E"][0].body;
    let Let { value, .. } = reaction[0] else {
        panic!()
    };
    assert!(matches!(slot(&plan, value), SlotRef::EventField(0)));
    let SetField { target, value, .. } = reaction[2] else {
        panic!()
    };
    assert!(matches!(slot(&plan, target), SlotRef::Param(0)));
    assert!(matches!(slot(&plan, value), SlotRef::Param(1)));
}

#[test]
fn random_is_an_action_binding_not_a_pure_function() {
    use meanwhile_blueprint::mw;
    use meanwhile_compiler::compile_mw;
    let source = r#"pack p @1
        component C on node { n: int }
        action Pick(maximum: int) on C requires write {
            let offset = random(self:C.n + 1, maximum)
            set self:C.n = offset
        }
        action Twice(root: node) requires write {
            call root:C.Pick(20)
            call root:C.Pick(50)
        }"#;
    let compile = |s: &str| compile_mw(&[mw::parse(s).unwrap()]).unwrap();
    let plan = compile(source);
    let body = &plan.actions["p.Twice"].body;
    let [Guard { .. }, Random { name: a, .. }, SetField { value: x, .. }, Guard { .. }, Random { name: b, .. }, SetField { value: y, .. }] =
        body.as_slice()
    else {
        panic!()
    };
    assert_ne!(a, b);
    assert!(matches!(slot(&plan, *x), SlotRef::Param(1)));
    assert!(matches!(slot(&plan, *y), SlotRef::Param(2)));
    assert_eq!(
        plan.pack_digest,
        compile(&source.replace("1, maximum", "(1), (maximum)")).pack_digest
    );
    assert_ne!(
        plan.pack_digest,
        compile(&source.replace("+ 1", "+ 2")).pack_digest
    );

    // A previously legal local function named random keeps its old semantics.
    let local = format!("{source} fn random(a: int, b: int) -> int {{ return a }}");
    assert!(matches!(
        compile(&local).actions["p.Twice"].body[1],
        Let { .. }
    ));
    for bad in [
        "view V() { project { n: random(0, 1) } }",
        "fn f() -> int { return random(0, 1) }",
        "action A() requires read { let n = random(1, 2) }",
        "action A() requires write { guard random(0, 1) == 1 }",
        "action A() requires write { let n = random(1) }",
        "action A() requires write { let n = random(n, 1) }",
        "action A() requires write { let n = random(1, true) }",
        "action A() requires write { let n = random('x', 1) }",
        "action A() requires write { let n = random(0, 1) + 1 }",
    ] {
        if let Ok(doc) = mw::parse(&format!("pack p @1 {bad}")) {
            assert!(compile_mw(&[doc]).is_err(), "{bad}");
        }
    }
}

#[test]
fn top_level_entities_form_one_ordered_initializer_with_source_locations() {
    use meanwhile_blueprint::mw;
    use meanwhile_compiler::compile_mw;
    let schema = r#"pack p @1
        component Anchor on node {}
        component Location on node requires Anchor { at: node, offset: float }
        component Link on edge indexed {}
        component Route on edge requires Link { dest: node }
        component Named on node { link: edge }
    "#;
    let entities = r#"
        node b {}
        node a id "room" { Location { at: b, offset: -1.5 } Anchor {} }
        edge path from a to b { Route { dest: b } Link {} }
        node label { Named { link: path } }
    "#;
    let source = format!("{schema}{entities}");
    let doc = mw::parse(&source).unwrap();
    let action = &doc.doc["actions"]["Initialize"];
    assert_eq!(action["required_perm"], "write");
    assert!(action["params"].as_object().unwrap().is_empty());
    assert_eq!(action["body"].as_array().unwrap().len(), 4);
    assert_eq!(action["body"][0]["id"], r#""b""#);
    assert_eq!(action["body"][1]["id"], r#""room""#);
    assert_eq!(action["body"][2]["id"], r#""path""#);
    let at = doc.locate("actions.Initialize.body.2.components.Route.dest");
    assert_eq!(&source[at.start..at.end], "b");
    let plan = compile_mw(&[doc]).unwrap();
    let explicit = format!("{schema} action Initialize() requires write {{ {entities} }}");
    let other = compile_mw(&[mw::parse(&explicit).unwrap()]).unwrap();
    assert_eq!(plan.pack_digest, other.pack_digest);
}

#[test]
fn top_level_entities_reject_invalid_blocks_and_initializer_conflicts() {
    use meanwhile_blueprint::mw;
    for (body, reason) in [
        ("graph Seed {}", "graph was removed"),
        (
            "action Initialize() requires write {} node a {}",
            "duplicate actions.Initialize",
        ),
        (
            "node a {} action Initialize() requires write {}",
            "duplicate actions.Initialize",
        ),
        ("node a { C {} C {} }", "duplicate component"),
        ("node a { C { x: 1, x: 2 } }", "duplicate field"),
        ("node a {} edge b from a to a {}", "at least one component"),
        ("node a { C { x: random(1, 2) } }", "random requires"),
        ("patch a:C {}", "unknown declaration"),
    ] {
        let error = mw::parse(&format!("pack p @1 {body}")).unwrap_err();
        assert!(error.message.contains(reason), "{body}: {error}");
    }
}

#[test]
fn initializers_check_components_and_reference_kinds_across_packages() {
    use meanwhile_blueprint::mw;
    use meanwhile_compiler::compile_mw;
    let dep =
        "pack dep @1 component Tag on node {} component Label on node requires Tag { s: str }";
    let check = |body: &str| {
        let source = format!("pack p @1 use dep @1 component E on edge {{}} {body}");
        compile_mw(&[mw::parse(dep).unwrap(), mw::parse(&source).unwrap()])
    };
    check("node a { dep::Tag {} dep::Label { s: 'ok' } } edge loopback from a to a { E {} }")
        .unwrap();
    let (i, err) = check("node a { dep::Label { s: 'ok' } }").unwrap_err();
    assert_eq!(i, 1);
    assert!(err.message.contains("dep.Label requires dep.Tag"));
    for body in [
        "node a { E {} }",
        "node a {} node a {}",
        "node a {} edge a from a to a { E {} }",
        "edge b from a to a { E {} } node a {}",
        "node a {} action Test() requires write { check a has dep::Tag }",
        "node a { dep::Tag {} dep::Label {} }",
        "node a { dep::Tag {} dep::Label { s: 1 } }",
        "node a {} edge b from a to a { E {} } edge c from b to a { E {} }",
    ] {
        assert!(check(body).is_err(), "{body}");
    }
}

#[test]
fn mw_creation_only_attaches_inline_components_and_never_folds_a_patch() {
    use meanwhile_blueprint::mw;
    let source = r#"pack p @1
        component Label on node { name: str }
        component Passage on edge { open: bool }
        component Route on edge requires Passage { dest: node }
        component Audit on edge { was_open: bool }
        action Build(root: node, key: str) requires write {
            node bare {}
            node hall id key { Label { name: key } }
            patch hall:Label { name: 'East Hall' }
            edge door from root to hall id 'entry' {
                Passage { open: false }
                Route { dest: hall }
            }
            patch door:Audit { was_open: true }
        }
    "#;
    let doc = mw::parse(source).unwrap();
    let route = doc.locate("actions.Build.body.3.components.Route");
    assert!(source[route.start..].starts_with("Route { dest:"));
    let plan = meanwhile_compiler::compile_mw(&[doc]).unwrap();
    let [CreateNode {
        components: bare, ..
    }, CreateNode {
        components: hall, ..
    }, Patch {
        component: update, ..
    }, CreateEdge {
        components: door, ..
    }, Patch {
        component: audit, ..
    }] = plan.actions["p.Build"].body.as_slice()
    else {
        panic!("expected three creates and two ordered patches")
    };
    assert!(bare.is_empty());
    assert!(hall.contains_key(&plan.comp_by_name["p.Label"]));
    assert_eq!(*update, plan.comp_by_name["p.Label"]);
    assert_eq!(door.len(), 2);
    assert!(door.contains_key(&plan.comp_by_name["p.Passage"]));
    assert!(door.contains_key(&plan.comp_by_name["p.Route"]));
    assert_eq!(*audit, plan.comp_by_name["p.Audit"]);
}

#[test]
fn mw_creation_rejects_removed_syntax_and_bare_edges() {
    use meanwhile_blueprint::mw;
    let parse = |body: &str| {
        mw::parse(&format!(
            "pack p @1 action A(n: node) requires write {{ {body} }}"
        ))
    };
    for old in [
        "create node as x id 'x' patch x:C {}",
        "create edge from n to n as arc id 'x' patch arc:E {}",
    ] {
        assert!(parse(old)
            .unwrap_err()
            .message
            .contains("create was removed"));
    }
    assert!(parse("edge arc from n to n {} patch arc:E {}").is_err());
}

#[test]
fn mw_action_checks_reject_bad_bindings_types_and_unbounded_scans() {
    for stmt in [
        "guard 42 else 'wrong type'",
        "guard false else 1",
        "let copy = copy",
        "let root = 1",
        "let x = 1 let x = 2",
        "let n = 1 set root:C.flag = n",
        "node x id root { C { flag: true } }",
        "node x { C { flag: x has C } }",
        "edge arc from root to 1 id 'bad' { E {} }",
        "edge arc from root to root id 42 { E {} }",
        "for root in root -> E scan 2 limit 1 {}",
        "for edge in root -> E scan 2 limit 1 {}",
        "for arc in root -> E scan 2 limit 1 {} check arc has E",
        "for arc in root -> E scan 2 limit 1 { set arc:C.flag = true }",
        "for arc in root -> E scan 0 limit 1 {}",
        "for arc in root -> E scan 1 limit 0 {}",
        "for arc in root -> Plain scan 2 limit 1 {}",
    ] {
        let source = format!("pack p @1 component C on node {{ flag: bool }} component E on edge indexed {{}} component Plain on edge {{}} action A(root: node) requires write {{ {stmt} }}");
        let parsed = meanwhile_blueprint::mw::parse(&source);
        if let Ok(doc) = parsed {
            assert!(meanwhile_compiler::compile_mw(&[doc]).is_err(), "{stmt}");
        }
    }
}
