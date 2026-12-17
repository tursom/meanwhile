#![forbid(unsafe_code)]

use meanwhile_blueprint::*;
use meanwhile_compiler::{compile_pack_set, PlanCache};
use meanwhile_model::{ErrorCode, Value};

fn parse(body: &str) -> BlueprintDoc {
    BlueprintDoc::from_yaml(&format!(
        "format: meanwhile.blueprint/2\npack: {{id: p, version: 1}}\n{body}"
    ))
    .unwrap()
}

const GRAPHS: &str = r#"components:
  E: {target: edge, edge_index: true, fields: {cost: {type: int}}}
  N: {target: node, fields: {key: {type: str}}}
  A: {target: any}
predicates:
  allowed: {params: {e: 'ref(edge)'}, expr: 'get(e,E.cost) >= 0'}
capabilities:
  Enabled: {expr: 'has(self, N)'}
queries:
  Q:
    params: {root: 'ref(node)', offset: int}
    body:
      - op: graph_op
        seed: root
        graph:
          op: neighbors
          direction: both
          limit: 2
          edge_filter: {primary_comp: E, required_all: [E], required_any: [A, E]}
          edge_guard: 'allowed(edge)'
          node_filter: 'Enabled(node)'
      - op: graph_op
        graph: {op: aggregate, direction: outgoing, reducer: sum, value_expr: 'get(edge,E.cost)', limit: 12}
      - op: graph_op
        graph: {op: shortest_path, direction: incoming, cost_expr: 'get(edge,E.cost)', target_filter: 'has(node,N)', max_cost: {t: int, v: 9}}
      - op: graph_op
        graph: {op: propagate, direction: both, hop_step: 'acc - get(edge,E.cost)', threshold: {t: int, v: 0}, merge: max_strength, cycle: no_revisit_node}
      - op: graph_op
        graph: {op: traverse, direction: outgoing, overlay_ref_comp: [N, key], max_depth: 3}
      - op: project
        fields: {score: 'offset + acc'}"#;

#[test]
fn five_graph_specs_masks_and_pure_inlined_predicates() {
    let plan = compile_pack_set(&[parse(GRAPHS)]).unwrap();
    let [GraphOpSpec::Neighbors {
        edge_filter,
        edge_guard: Some(guard),
        ..
    }, GraphOpSpec::Aggregate {
        reducer: AggregateKind::Sum,
        ..
    }, GraphOpSpec::ShortestPath {
        max_cost: Some(Value::Int(9)),
        ..
    }, GraphOpSpec::Propagate { hop_step, .. }, GraphOpSpec::Traverse {
        overlay_ref_comp: Some((comp, field)),
        ..
    }] = plan.graph_specs.as_slice()
    else {
        panic!()
    };
    assert_eq!(*comp, plan.comp_by_name["p.N"]);
    assert_eq!(field, "key");
    assert_eq!(edge_filter.primary_comp, Some(plan.comp_by_name["p.E"]));
    assert!(edge_filter.required_all.contains(plan.comp_by_name["p.E"]));
    assert!(edge_filter
        .required_any
        .unwrap()
        .contains(plan.comp_by_name["p.A"]));
    assert!(matches!(
        plan.expr_plans[*hop_step as usize].ops[0],
        ExprOp::LoadSlot(_, SlotRef::Accumulator)
    ));
    assert!(!plan.expr_plans[*guard as usize]
        .ops
        .iter()
        .any(|op| matches!(op, ExprOp::LoadSlot(_, SlotRef::Param(_)))));
    for (i, stmt) in plan.queries["p.Q"].body[..5].iter().enumerate() {
        assert!(matches!(stmt,QueryStmt::GraphOp {graph,..} if *graph as usize == i));
        assert_eq!(
            plan.source_map[&(0x4000_0000 + i as u32)].rule,
            format!("queries.Q.body.{i}.graph")
        );
    }
}

#[test]
fn graph_slots_types_and_permissions_are_fail_closed() {
    for (before, after) in [
        ("allowed(edge)", "offset > 0"),
        ("allowed(edge)", "event.visible"),
        ("allowed(edge)", "patch(edge,E)"),
        ("allowed(edge)", "get(edge, E.cost)"),
        ("allowed(edge)", "allowed(node)"),
        ("acc - get(edge,E.cost)", "acc - offset"),
        ("acc - get(edge,E.cost)", "set_field(edge,E)"),
        ("acc - get(edge,E.cost)", "true"),
        ("required_all: [E]", "required_all: [N]"),
        ("primary_comp: E", "primary_comp: A"),
        ("reducer: sum", "reducer: all"),
        ("max_cost: {t: int, v: 9}", "max_cost: {t: str, v: nine}"),
        ("[N, key]", "[N, bad]"),
        ("limit: 2", "limit: 0"),
    ] {
        let err = compile_pack_set(&[parse(&GRAPHS.replace(before, after))])
            .expect_err(after)
            .remove(0);
        assert!(
            err.span.unwrap().rule.starts_with("queries.Q.body."),
            "{after}"
        );
    }
}

#[test]
fn node_count_does_not_consume_edge_bits() {
    let fillers = (0..128)
        .map(|n| format!("  B{n}: {{target: node}}\n"))
        .collect::<String>();
    let src = GRAPHS.replace("  E: {", &format!("{fillers}  E: {{"));
    let plan = compile_pack_set(&[parse(&src)]).unwrap();
    assert_eq!(plan.comp_by_name["p.A"].0, 0);
    assert_eq!(plan.comp_by_name["p.E"].0, 1);
    assert_eq!(plan.comp_by_name["p.B0"].0, 128);
    assert_eq!(plan.comp_by_name["p.N"].0, 256);
    let GraphOpSpec::Neighbors { edge_filter, .. } = &plan.graph_specs[0] else {
        panic!()
    };
    assert!(edge_filter.required_all.contains(plan.comp_by_name["p.E"]));
    for name in ["p.A", "p.E"] {
        assert!(edge_filter
            .required_any
            .unwrap()
            .contains(plan.comp_by_name[name]));
    }
}

#[test]
fn overflow_component_ids_do_not_disappear_from_edge_masks() {
    // A and the 127 B components all participate in ORs and sort before E.
    let names = (0..127).map(|n| format!("B{n:03}")).collect::<Vec<_>>();
    let fillers = names
        .iter()
        .map(|n| format!("  {n}: {{target: edge}}\n"))
        .collect::<String>();
    let src = GRAPHS
        .replace("  E: {", &format!("{fillers}  E: {{"))
        .replace("required_all: [E]", "required_all: [B126, E]")
        .replace(
            "op: aggregate,",
            &format!(
                "op: aggregate, edge_filter: {{required_any: [{}]}},",
                names.join(", ")
            ),
        );
    let plan = compile_pack_set(&[parse(&src)]).unwrap();
    assert_eq!(plan.comp_by_name["p.B126"].0, 127);
    assert_eq!(plan.comp_by_name["p.E"].0, 128);
    assert_eq!(plan.comp_by_name["p.N"].0, 129);
    let GraphOpSpec::Aggregate {
        edge_filter: other, ..
    } = &plan.graph_specs[1]
    else {
        panic!()
    };
    assert!(other
        .required_any
        .unwrap()
        .contains(plan.comp_by_name["p.B126"]));
    let GraphOpSpec::Neighbors {
        edge_guard: Some(id),
        edge_filter,
        ..
    } = &plan.graph_specs[0]
    else {
        panic!()
    };
    assert!(edge_filter.required_any.is_none());
    assert!(edge_filter
        .required_all
        .contains(plan.comp_by_name["p.B126"]));
    assert_eq!(edge_filter.primary_comp, Some(plan.comp_by_name["p.E"]));
    let ops = &plan.expr_plans[*id as usize].ops;
    assert_eq!(
        ops.iter()
            .filter(|op| matches!(op,ExprOp::HasComp(_,_,c) if c.0>=128))
            .count(),
        2
    );
    assert!(ops
        .iter()
        .any(|op| matches!(op,ExprOp::HasComp(_,_,c) if *c == plan.comp_by_name["p.A"])));
}

const WRITES: &str = r#"components:
  C: {target: node, fields: {clock: {type: 'ref(node)'}, n: {type: int}}}
indexes:
  I: {target: C, order_by: [clock, n, entity_id]}
extension_points:
  Break:
    params: {clock: 'ref(node)', now: int, target: int}
    returns: optional(int)
    reducer: min_non_null
    hooks: {z: 'null', a: 'now + 1'}
actions:
  Write:
    params: {a: 'ref(node)', b: 'ref(node)'}
    required_perm: write
    body:
      - {op: transfer, from: a, to: b, component: C, field: n, amount: '2'}
      - {op: patch, target: b, component: C, fields: {n: '3'}}
      - {op: reduce_hooks, hook: Break, args: {clock: a, now: '2', target: '9'}, reducer: min_non_null}
      - op: step_loop
        index: I
        clock: a
        target: '9'
        component: C
        field: n
        max_steps: 10000
        hook: Break
        body:
          - {op: guard, expr: 'node == a and start <= end'}
          - {op: bridge, bridge: other, fields: {status: checkpoint}}
views:
  Next:
    params: {a: 'ref(node)'}
    body:
      - {op: index_min, index: I, prefix: [a], gt: '0', lte: '5'}"#;

#[test]
fn step_body_and_hook_signatures_and_index_types() {
    let plan = compile_pack_set(&[parse(WRITES)]).unwrap();
    let hooks = &plan.extension_hooks["p.Break"];
    assert_eq!((&*hooks[0].hook_name, &*hooks[1].hook_name), ("a", "z"));
    let ActionStmt::StepLoop { body, .. } = &plan.actions["p.Write"].body[3] else {
        panic!()
    };
    let ActionStmt::Guard { expr } = body[0] else {
        panic!()
    };
    assert!(matches!(
        plan.expr_plans[expr as usize].ops[0],
        ExprOp::LoadSlot(_, SlotRef::CurrentNode)
    ));
    for (old, new) in [
        ("[clock, n, entity_id]", "[n, clock, entity_id]"),
        ("prefix: [a]", "prefix: ['3']"),
        ("gt: '0'", "gt: 'true'"),
        ("amount: '2'", "amount: 'true'"),
        ("now: int", "now: bool"),
        ("max_steps: 10000", "max_steps: 10001"),
        ("required_perm: write", "required_perm: read"),
        ("fields: {n: '3'}", "fields: {k: '3'}"),
        ("hook: Break, args: {clock: a,", "hook: Break, args: {"),
    ] {
        assert!(
            compile_pack_set(&[parse(&WRITES.replace(old, new))]).is_err(),
            "{new}"
        );
    }
}

#[test]
fn cache_rebinds_source_spans_for_equivalent_text() {
    let cache = PlanCache::new(1);
    let a = cache.get_or_compile(&[parse(WRITES)]).unwrap();
    let b = cache
        .get_or_compile(&[parse(&format!("# padding\n{WRITES}"))])
        .unwrap();
    assert_eq!(a.pack_digest, b.pack_digest);
    for (id, span) in &a.source_map {
        assert_eq!(span.line + 1, b.source_map[id].line);
    }
    let err = cache
        .get_or_compile(&[parse(&WRITES.replace("start <= end", "false + end"))])
        .unwrap_err()
        .remove(0);
    assert_eq!(err.code, ErrorCode::CompileError);
}
