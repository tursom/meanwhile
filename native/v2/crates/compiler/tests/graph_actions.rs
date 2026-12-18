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
