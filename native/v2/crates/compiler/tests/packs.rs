#![forbid(unsafe_code)]

use meanwhile_blueprint::*;
use meanwhile_compiler::{compile_pack_set, PlanCache};
use meanwhile_model::{ErrorCode, Hash32};
use std::sync::{Arc, Barrier};

fn rpg_docs() -> [BlueprintDoc; 3] {
    [
        include_str!("../../../../../schema/blueprints/std.time_stepped.json"),
        include_str!("../../../../../schema/blueprints/std.speech.json"),
        include_str!("../../../../../schema/blueprints/std.spatial.json"),
    ]
    .map(|src| BlueprintDoc::from_json(src).unwrap())
}

const COLLAB: &str = include_str!("../../../../../packs/km/collab/blueprint.yaml");
const API: &str = include_str!("../../../../../packs/km/api/blueprint.yaml");
const TIME_WALL: &str = include_str!("../../../../../schema/blueprints/std.time_wall.json");

fn km_docs() -> [BlueprintDoc; 3] {
    [
        parse(COLLAB),
        parse(API),
        BlueprintDoc::from_json(TIME_WALL).unwrap(),
    ]
}

fn parse(src: &str) -> BlueprintDoc {
    BlueprintDoc::from_yaml(src).unwrap()
}

#[test]
fn step_slots_event_fields_cross_pack_edge_guard_and_map() {
    let docs = rpg_docs();
    let plan = compile_pack_set(&docs).unwrap();
    let action = &plan.actions["std.time_stepped.Advance"];
    assert!(matches!(
        plan.expr_plans[action.guards[0] as usize].ops[0],
        ExprOp::LoadSlot(_, SlotRef::Param(1))
    ));
    let ActionStmt::StepLoop {
        clock,
        index,
        component,
        hook,
        body,
        ..
    } = &action.body[0]
    else {
        panic!()
    };
    assert_eq!(
        *component,
        plan.comp_by_name["std.time_stepped.SteppedClock"]
    );
    assert_eq!(index, "std.time_stepped.stepped_due");
    assert!(plan.extension_hooks[hook.as_ref().unwrap()].is_empty());
    assert!(matches!(
        plan.expr_plans[*clock as usize].ops[0],
        ExprOp::LoadSlot(_, SlotRef::Param(0))
    ));
    let ActionStmt::Emit { fields, occurrence } = &body[0] else {
        panic!()
    };
    for (i, name) in ["start", "end", "checkpoint"].iter().enumerate() {
        assert!(
            matches!(plan.expr_plans[fields[*name] as usize].ops[0],ExprOp::LoadSlot(_,SlotRef::Local(j)) if j as usize == i+2)
        );
    }
    let cond = plan.reactions_by_occ[occurrence][0].filter_expr.unwrap();
    assert!(matches!(
        plan.expr_plans[cond as usize].ops[0],
        ExprOp::LoadSlot(_, SlotRef::EventField(0))
    ));
    let filter = plan.indexes[index].filter_expr.unwrap();
    assert_eq!(plan.expr_plans[filter as usize].fields, ["active"]);
    assert!(plan.views.contains_key("std.time_stepped.Clock"));
    let GraphOpSpec::Neighbors {
        edge_filter,
        edge_guard: Some(id),
        ..
    } = &plan.graph_specs[0]
    else {
        panic!()
    };
    assert_eq!(
        edge_filter.primary_comp,
        Some(plan.comp_by_name["std.spatial.Passage"])
    );
    assert!(matches!(
        plan.expr_plans[*id as usize].ops[0],
        ExprOp::LoadSlot(_, SlotRef::CurrentEdge)
    ));
    assert_eq!(
        plan.source_map[id],
        docs[1].span("reactions.0.body.0.graph.edge_guard")
    );
    let mut pc = 0xc000_0000;
    for (i, expr) in plan.expr_plans.iter().enumerate() {
        for _ in &expr.ops {
            assert_eq!(plan.source_map[&pc], plan.source_map[&(i as u32)]);
            pc += 1;
        }
    }
}

#[test]
fn closure_is_deterministic_and_content_addressed() {
    let mut docs = km_docs();
    let a = compile_pack_set(&docs).unwrap();
    assert_eq!(
        a.pack_order
            .iter()
            .map(|p| p.0.as_str())
            .collect::<Vec<_>>(),
        ["std.time_wall", "km.api", "km.collab"]
    );
    assert_ne!(a.pack_digest, Hash32([0; 32]));
    assert_eq!(a.queries.len(), 5);
    assert!(a.search_indexes["km.api.notes"].scope_partitioned);
    assert_eq!(
        a.comp_schemas[&a.comp_by_name["km.api.Clause"]]
            .requires
            .len(),
        2
    );
    let QueryStmt::ExpandOverlay { required_comps, .. } = &a.queries["km.api.Trace"].body[0] else {
        panic!()
    };
    assert_eq!(required_comps, &["km.api.Invocation", "km.api.Attempt"]);
    docs.reverse();
    docs[2] = parse(&format!("# note\n{COLLAB}"));
    let b = compile_pack_set(&docs).unwrap();
    assert_eq!(a.pack_digest, b.pack_digest);
    assert_eq!(a.comp_by_name, b.comp_by_name);
    docs[0].pack.version += 1;
    assert!(compile_pack_set(&docs).is_err());
    docs[1].requires[0].version += 1;
    assert_ne!(a.pack_digest, compile_pack_set(&docs).unwrap().pack_digest);
}

#[test]
fn filter_priority_uses_resolved_names_across_nested_bodies_and_views() {
    let base = parse(
        r#"format: meanwhile.blueprint/2
pack: {id: a.base, version: 1}
components:
  A: {target: any}
  B: {target: edge, edge_index: true}
  C: {target: edge}
  D: {target: any}
  E: {target: edge}
  F: {target: node, requires: [A]}"#,
    );
    let user = parse(
        r#"format: meanwhile.blueprint/2
pack: {id: app, version: 1}
requires: [{id: a.base, version: 1}]
components:
  D: {target: edge}
occurrences:
  Start: {fields: {src: 'ref(node)'}}
reactions:
  - on: Start
    body:
      - op: for_each
        seed: event.src
        limit: 1
        graph: {op: neighbors, direction: outgoing, limit: 2, edge_filter: {primary_comp: B}}
        body:
          - op: for_each
            seed: node
            limit: 1
            graph: {op: neighbors, direction: incoming, limit: 2, edge_filter: {required_any: [a.base.D, E]}}
            body: []
views:
  V:
    body:
      - op: graph_op
        graph: {op: neighbors, direction: incoming, limit: 2, edge_filter: {required_all: [E, C]}}"#,
    );
    let mut docs = [user, base];
    let a = compile_pack_set(&docs).unwrap();
    docs.reverse();
    let b = compile_pack_set(&docs).unwrap();
    assert_eq!(a.comp_by_name, b.comp_by_name);
    for (id, name) in [
        "a.base.D", "a.base.E", "a.base.C", "a.base.B", "app.D", "a.base.A",
    ]
    .iter()
    .enumerate()
    {
        assert_eq!(a.comp_by_name[*name].0, id as u32);
    }
    let node = a.comp_by_name["a.base.F"];
    assert_eq!(node.0, 128);
    assert_eq!(a.comp_schemas[&node].requires, [a.comp_by_name["a.base.A"]]);
}

#[test]
fn lru_hits_refresh_order_and_capacity_zero_disables_reuse() {
    let docs = rpg_docs();
    let cache = PlanCache::new(2);
    let first = cache.get_or_compile(&docs[..1]).unwrap();
    let second = cache.get_or_compile(&docs[2..]).unwrap();
    assert!(Arc::ptr_eq(
        &first,
        &cache.get_or_compile(&docs[..1]).unwrap()
    ));
    cache.get_or_compile(&docs).unwrap();
    assert!(Arc::ptr_eq(
        &first,
        &cache.get_or_compile(&docs[..1]).unwrap()
    ));
    assert!(!Arc::ptr_eq(
        &second,
        &cache.get_or_compile(&docs[2..]).unwrap()
    ));
    let disabled = PlanCache::new(0);
    assert!(!Arc::ptr_eq(
        &disabled.get_or_compile(&docs).unwrap(),
        &disabled.get_or_compile(&docs).unwrap()
    ));
    assert_eq!(
        cache.get_or_compile(&docs[1..2]).unwrap_err()[0].code,
        ErrorCode::SchemaInvalid
    );
}

#[test]
fn concurrent_cache_misses_share_one_plan() {
    let cache = PlanCache::new(1);
    let gate = Barrier::new(8);
    let docs = km_docs();
    std::thread::scope(|s| {
        let threads: Vec<_> = (0..8)
            .map(|_| {
                s.spawn(|| {
                    gate.wait();
                    cache.get_or_compile(&docs).unwrap()
                })
            })
            .collect();
        let plans: Vec<_> = threads.into_iter().map(|t| t.join().unwrap()).collect();
        assert!(plans.iter().all(|plan| Arc::ptr_eq(&plans[0], plan)));
    });
}
