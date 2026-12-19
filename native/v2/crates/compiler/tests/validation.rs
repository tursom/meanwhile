#![forbid(unsafe_code)]

use meanwhile_blueprint::{BlueprintDoc, GraphAst, QueryStmt};
use meanwhile_compiler::compile_pack_set;
use meanwhile_model::{BudgetLimit, ErrorCode::*, KernelError};

fn doc(id: &str, body: &str) -> BlueprintDoc {
    BlueprintDoc::from_yaml(&format!(
        "format: meanwhile.blueprint/2\npack: {{ id: {id}, version: 1 }}\n{body}"
    ))
    .unwrap()
}

fn reject(docs: &[BlueprintDoc]) -> KernelError {
    let err = compile_pack_set(docs).unwrap_err().remove(0);
    let span = err.span.as_ref().unwrap();
    assert!(
        span.line > 1 && span.col > 0 && !span.pack_id.is_empty() && !span.rule.is_empty(),
        "{err:?}"
    );
    err
}

#[test]
fn dependencies_are_exact_and_report_the_back_edge() {
    let a = doc("a", "requires:\n  - { id: b, version: 1 }");
    let b = doc("b", "requires:\n  - { id: a, version: 1 }");
    let err = reject(&[a.clone(), b]);
    assert_eq!(err.code, CycleDetected);
    let span = err.span.unwrap();
    assert_eq!(
        (
            span.pack_id.as_str(),
            span.rule.as_str(),
            span.line,
            span.col
        ),
        ("b", "requires.0", 4, 3)
    );
    assert_eq!(reject(std::slice::from_ref(&a)).code, SchemaInvalid);
    assert_eq!(reject(&[a.clone(), a]).code, SchemaInvalid);
    let x = doc("x", "components: { C: { target: node } }");
    let y = doc("y", "components: { C: { target: node } }");
    let extra = doc("z", "components: { D: { target: node, requires: [x.C] } }");
    assert_eq!(reject(&[extra, x.clone()]).code, SchemaInvalid);
    let ambiguous = doc("z","requires: [{id: x, version: 1}, {id: y, version: 1}]\ncomponents: { D: { target: node, requires: [C] } }");
    assert_eq!(reject(&[ambiguous, x, y]).code, SchemaInvalid);
}

#[test]
fn component_cycles_targets_and_defaults() {
    let cycle = doc(
        "p",
        "components:\n  C: {target: any, requires: [D]}\n  D: {target: any, requires: [C]}",
    );
    assert_eq!(reject(&[cycle]).code, CycleDetected);
    let sparse_cycle = doc(
        "p",
        "components:\n  C: {target: node, requires: [D]}\n  D: {target: node, requires: [C]}",
    );
    let err = reject(&[sparse_cycle]);
    assert_eq!(err.code, CycleDetected);
    assert_eq!(err.span.unwrap().rule, "components.D.requires.0");
    for invalid in [
        "C: {target: node, edge_index: true}",
        "C: {target: edge, requires: [N]}\n  N: {target: node}",
        "C: {target: node, requires: [E]}\n  E: {target: node, ephemeral: true}",
        "C: {target: node, fields: {x: {type: float32}}}",
        "C: {target: node, fields: {x: {type: int, default: 1.2}}}",
        "C: {target: node, fields: {x: {type: int, min: 1, default: 0}}}",
        "C: {target: node, fields: {x: {type: int, default: null}}}",
        "C: {target: node, fields: {x: {type: bool, max: 1}}}",
        "C: {target: node, fields: {x: {type: 'optional(nope)'}}}",
        "C: {target: node, fields: {x: {type: 'list(str)', default: ['ok', 1]}}}",
    ] {
        assert_eq!(
            reject(&[doc("p", &format!("components:\n  {invalid}"))]).code,
            SchemaInvalid,
            "{invalid}"
        );
    }
    compile_pack_set(&[doc("p","scope_facets: { f: { privileged: true, fields: { x: { type: 'optional(str)', default: null } } } }")]).unwrap();
}

const ACTION: &str = "components:\n  C: { target: node, fields: { count: { type: int } } }\nactions:\n  Change:\n    params: { subject: 'ref(edge)' }\n    required_perm: write\n    body:\n      - op: patch\n        target: subject\n        component: C\n        fields: { count: '42' }";

#[test]
fn node_only_patch_on_edge_points_at_target() {
    let err = reject(&[doc("p", ACTION)]);
    assert_eq!(err.code, CompileError);
    let span = err.span.unwrap();
    assert_eq!(
        (span.rule.as_str(), span.line, span.col),
        ("actions.Change.body.0.target", 11, 9)
    );
}

#[test]
fn every_ephemeral_write_including_nested_reactions_is_rejected() {
    let err = reject(&[doc(
        "p",
        &ACTION.replace("target: node", "target: node, ephemeral: true"),
    )]);
    assert_eq!(err.code, EphemeralWriteForbidden);
    let span = err.span.unwrap();
    assert_eq!((span.line, span.col), (10, 7));
    for stmt in [
        "patch, target: node, fields: {count: '1'}",
        "set_field, target: node, field: count, value: '1'",
        "transfer, from: node, to: event.src, field: count, amount: '1'",
        "step_loop, index: idx, clock: node, target: '2', field: count, max_steps: 2, body: []",
    ] {
        let src = format!("components:\n  E: {{ target: node, ephemeral: true, fields: {{count: {{type: int}}}} }}
occurrences: {{ Start: {{fields: {{src: 'ref(node)'}}}} }}
reactions:
  - on: Start
    body:
      - op: for_each
        seed: event.src
        graph: {{ op: neighbors, direction: outgoing, limit: 2 }}
        limit: 2
        body:
          - {{ component: E, op: {stmt} }}");
        let err = reject(&[doc("p", &src)]);
        assert_eq!(err.code, EphemeralWriteForbidden);
        let span = err.span.unwrap();
        assert_eq!(
            (span.rule.as_str(), span.line, span.col),
            ("reactions.0.body.0.body.0", 14, 11)
        );
    }
}

#[test]
fn missing_and_excessive_steps_are_located_even_before_name_resolution() {
    for (limit, code) in [
        ("", SchemaInvalid),
        ("max_steps: 0", BudgetExceeded),
        ("max_steps: 10001", BudgetExceeded),
    ] {
        let src = format!("actions:\n  Run:\n    required_perm: write\n    body:\n      - op: step_loop\n        index: idx\n        clock: node\n        component: C\n        field: n\n        target: '100'\n        body: []\n        {limit}");
        let err = reject(&[doc("p", &src)]);
        assert_eq!(err.code, code);
        let span = err.span.unwrap();
        assert_eq!(
            (span.line, span.col),
            if limit.is_empty() { (7, 7) } else { (14, 9) }
        );
    }
}

const TRAVERSE: &str = "queries:\n  Q:\n    body:\n      - op: graph_op\n        graph:\n          op: traverse\n          direction: outgoing\n          max_depth: 128";

#[test]
fn every_budget_dimension_has_an_inclusive_ceiling() {
    let base = doc("p", TRAVERSE);
    compile_pack_set(std::slice::from_ref(&base)).unwrap();
    for i in 0..7 {
        let mut d = base.clone();
        let QueryStmt::GraphOp {
            graph: GraphAst::Traverse { budget, .. },
            ..
        } = &mut d.queries.get_mut("Q").unwrap().body[0]
        else {
            panic!()
        };
        assert_eq!(*budget, BudgetLimit::default());
        match i {
            0 => budget.max_vm_ops += 1,
            1 => budget.max_scans += 1,
            2 => budget.max_hops += 1,
            3 => budget.max_frontier += 1,
            4 => budget.max_nodes += 1,
            5 => budget.max_steps += 1,
            _ => budget.max_bytes += 1,
        }
        let err = reject(&[d]);
        assert_eq!(err.code, BudgetExceeded);
        assert!(err
            .span
            .unwrap()
            .rule
            .starts_with("queries.Q.body.0.graph.budget.max_"));
    }
    let err = reject(&[doc("p", &TRAVERSE.replace("128", "129"))]);
    assert_eq!(err.code, BudgetExceeded);
    let span = err.span.unwrap();
    assert_eq!((span.line, span.col), (10, 11));
    for stmt in [
        "index_range, index: I",
        "text_search, index: I, query: q",
        "semantic_search, index: I, query: q",
    ] {
        let src = format!("views:\n  Read:\n    body:\n      - {{op: {stmt}, limit: 1000001}}");
        assert_eq!(reject(&[doc("p", &src)]).code, BudgetExceeded);
    }
}

#[test]
fn unknown_field_is_located_in_the_original_guard() {
    let src = "components: { C: { target: node } }\nactions:\n  Check:\n    required_perm: write\n    guards:\n      - 'get(node, C.unknown) == 1'\n    body: []";
    let err = reject(&[doc("p", src)]);
    assert_eq!(err.code, SchemaInvalid);
    assert!(err.message.contains("unknown"));
    let span = err.span.unwrap();
    assert_eq!(
        (span.rule.as_str(), span.line, span.col),
        ("actions.Check.guards.0", 8, 7)
    );
}

#[test]
fn reject_unbounded_recursion_and_unpartitioned_search() {
    for src in [
        "predicates: {a: {expr: 'b()'}, b: {expr: 'a()'}}",
        "occurrences: {A: {fields: {}}, B: {fields: {}}}\nreactions:\n  - {on: A, body: [{op: emit, occurrence: B, fields: {}}]}\n  - {on: B, body: [{op: emit, occurrence: A, fields: {}}]}",
    ] { assert_eq!(reject(&[doc("p",src)]).code,CycleDetected); }
    let src = "components: {C: {target: node, fields: {s: {type: str}}}}\nsearch_indexes: {I: {target: C, fields: [s], analyzers: [token_bm25], scope_partitioned: false}}";
    assert_eq!(reject(&[doc("p", src)]).code, SchemaInvalid);
}

#[test]
fn index_filters_require_row_local_dependencies_even_inside_predicates() {
    let source = |filter: &str| {
        doc(
            "p",
            &format!(
                "components:
  Data:
    target: node
    fields:
      active: {{type: bool}}
      peer: {{type: 'ref(node)'}}
      links: {{type: 'list(ref(node))'}}
  Off: {{target: node, fields: {{disabled: {{type: bool}}}}}}
predicates:
  enabled: {{expr: 'not has(node, Off)'}}
  local: {{params: {{item: 'ref(node)'}}, expr: 'get(item, Data.active)'}}
indexes:
  live:
    target: Data
    where: '{filter}'
    order_by: [peer, entity_id]"
            ),
        )
    };
    for filter in [
        "not has(node, Off)",
        "not get(node, Off.disabled)",
        "active or enabled()",
        "get(peer, Data.active)",
        "has(choose(active, peer, node), Data)",
        "len(links) > 0",
        "acc > 0",
    ] {
        let err = reject(&[source(filter)]);
        assert_eq!(err.code, CompileError, "{filter}");
        assert!(err.message.contains("index filter"), "{err:?}");
        assert_eq!(err.span.unwrap().rule, "indexes.live.where");
    }
    compile_pack_set(&[source(
        "active and has(node, Data) and get(self, Data.active) and local(node)",
    )])
    .unwrap();
}

#[test]
fn index_names_are_shared_between_kinds_only_within_a_pack() {
    let ordered = "indexes: {I: {target: Data, order_by: [s]}}";
    let search = "search_indexes: {I: {target: Data, fields: [s], analyzers: [token_bm25]}}";
    let component = "components: {Data: {target: node, fields: {s: {type: str}}}}";
    let err = reject(&[doc("p", &format!("{component}\n{ordered}\n{search}"))]);
    assert_eq!(err.code, SchemaInvalid);
    assert_eq!(err.span.unwrap().rule, "search_indexes.I");
    compile_pack_set(&[
        doc("p", &format!("{component}\n{ordered}")),
        doc("q", &format!("{component}\n{search}")),
    ])
    .unwrap();
}

#[test]
fn empty_emissions_preserve_the_back_edge_location() {
    let src = "occurrences: {A: {fields: {}}, B: {fields: {}}}
reactions:
  - on: A
    body:
      - {op: emit, occurrence: B, fields: {}}
  - on: B
    body:
      - {op: emit, occurrence: A, fields: {}}";
    let err = reject(&[doc("p", src)]);
    assert_eq!(err.code, CycleDetected);
    let span = err.span.unwrap();
    assert_eq!(
        (span.rule.as_str(), span.line, span.col),
        ("reactions.1.body.0", 10, 7)
    );
}
