#![forbid(unsafe_code)]

use meanwhile_blueprint::*;
use meanwhile_compiler::{compile_inherited, compile_pack_set, PlanCache};
use meanwhile_model::CompTypeId;
use std::{collections::BTreeMap, sync::Arc};

const INVENTORY: &str = include_str!("../../../../../packs/rpg/inventory/blueprint.yaml");
const CLOTHING: &str = include_str!("../../../../../packs/rpg/clothing/blueprint.yaml");

fn parse(source: &str) -> BlueprintDoc {
    BlueprintDoc::from_yaml(source).unwrap()
}

fn digest(plan: &CompiledPackSet) -> String {
    plan.pack_digest
        .0
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect()
}

#[test]
fn legacy_digest_vectors() {
    let empty = compile_inherited(&[], &BTreeMap::new()).unwrap();
    assert_eq!(
        digest(&empty),
        "8350aa1466e5c57188349fa87b9a82196f4e582d39e81a95d28d0891f4b08771"
    );
    let docs = [parse(INVENTORY), parse(CLOTHING)];
    // Captured with the original edge-first-128/v1 compiler.
    for (n, expected) in [
        "5d17c1b8897ca9f225db1fb815323558c9a820d7131247b221022f098a522f5b",
        "d058b512577b4cfbad7c7c36b1495511bd434cee929389ac5bd44e0faa2777b4",
        "3b856fafe3d262dfa2608fc3f6d770cdb8d0b74cc3c0a9a5315335b2a043e8d0",
    ]
    .into_iter()
    .enumerate()
    {
        let plan = compile_pack_set(&docs[..n]).unwrap();
        assert_eq!(digest(&plan), expected);
        let locked = compile_inherited(&docs[..n], &plan.comp_by_name).unwrap();
        assert_ne!(locked.pack_digest, plan.pack_digest);
        assert_eq!(locked.comp_by_name, plan.comp_by_name);
    }
}

#[test]
fn clothing_installation_compiles_against_the_final_layout_and_reopens_from_cache() {
    let mut docs = [parse(INVENTORY), parse(CLOTHING)];
    let cache = PlanCache::new(4);
    let source = cache.get_or_compile(&docs[..1]).unwrap();
    let fresh = cache.get_or_compile(&docs).unwrap();
    let upgrade = cache
        .get_or_compile_inherited(&docs, &source.comp_by_name)
        .unwrap();
    assert_eq!(source.comp_by_name.len(), 10);
    for (name, id) in &source.comp_by_name {
        assert_eq!(upgrade.comp_by_name[name], *id);
        assert_ne!(fresh.comp_by_name[name], *id);
    }
    let new_ids: Vec<_> = upgrade
        .comp_by_name
        .iter()
        .filter(|(name, _)| name.starts_with("std.clothing."))
        .map(|(_, id)| id.0)
        .collect();
    assert_eq!(new_ids, (138..=144).collect::<Vec<_>>());
    let placement = CompTypeId(135);
    assert_eq!(upgrade.comp_schemas[&placement].requires, [CompTypeId(131)]);
    let index = &upgrade.indexes["std.inventory.worn_by"];
    assert_eq!(index.target_component, placement);
    assert!(upgrade.expr_plans[index.filter_expr.unwrap() as usize]
        .ops
        .iter()
        .any(|op| matches!(op, ExprOp::GetField(_, _, CompTypeId(135), _))));
    assert!(matches!(
        upgrade.actions["std.inventory.RegisterPlacement"].body[0],
        ActionStmt::SetField {
            component: CompTypeId(135),
            ..
        }
    ));

    docs.reverse();
    let reopen = cache
        .get_or_compile_inherited(&docs, &upgrade.comp_by_name)
        .unwrap();
    assert!(Arc::ptr_eq(&reopen, &upgrade));
    let sibling = cache
        .get_or_compile_inherited(&docs, &fresh.comp_by_name)
        .unwrap();
    assert_ne!(upgrade.pack_digest, sibling.pack_digest);
    assert_ne!(fresh.pack_digest, sibling.pack_digest);
    assert_eq!(
        sibling.indexes["std.inventory.worn_by"].target_component,
        CompTypeId(142)
    );
}

#[test]
fn inherited_filters_keep_the_complete_or_and_the_high_primary_bucket() {
    let mut text =
        String::from("format: meanwhile.blueprint/2\npack: {id: p, version: 1}\ncomponents:\n");
    for i in 0..128 {
        text.push_str(&format!("  E{i:03}: {{target: edge}}\n"));
    }
    text.push_str("  N: {target: node}\n");
    let source = compile_pack_set(&[parse(&text)]).unwrap();
    text.push_str(r#"  Added: {target: any, edge_index: true}
views:
  V:
    body:
      - op: graph_op
        graph:
          op: neighbors
          direction: outgoing
          edge_filter: {primary_comp: Added, required_all: [E126, Added], required_any: [E127, Added]}
          limit: 1
"#);
    let plan = compile_inherited(&[parse(&text)], &source.comp_by_name).unwrap();
    assert_eq!(plan.comp_by_name["p.N"], CompTypeId(128));
    let GraphOpSpec::Neighbors {
        edge_guard: Some(id),
        edge_filter,
        ..
    } = &plan.graph_specs[0]
    else {
        panic!()
    };
    assert_eq!(edge_filter.primary_comp, Some(CompTypeId(129)));
    assert!(edge_filter.required_all.contains(CompTypeId(126)));
    assert!(edge_filter.required_any.is_none());
    let tests: Vec<_> = plan.expr_plans[*id as usize]
        .ops
        .iter()
        .filter_map(|op| match op {
            ExprOp::HasComp(_, _, id) => Some(id.0),
            _ => None,
        })
        .collect();
    assert_eq!(tests, [129, 127, 129]);
}

#[test]
fn holes_are_reusable_but_bad_locks_fail_even_with_a_warm_cache() {
    let docs = [parse(
        r#"format: meanwhile.blueprint/2
pack: {id: p, version: 1}
components:
  Z: {target: edge}
  A: {target: any}
  B: {target: node}
  C: {target: node}
  D: {target: edge}
  F: {target: node}
"#,
    )];
    let cache = PlanCache::new(2);
    let mut layout = BTreeMap::from([
        ("p.Z".into(), CompTypeId(1)),
        ("p.F".into(), CompTypeId(u32::MAX)),
        ("p.C".into(), CompTypeId(129)),
    ]);
    let p = cache.get_or_compile_inherited(&docs, &layout).unwrap();
    assert_eq!(p.comp_by_name["p.D"], CompTypeId(0));
    assert_eq!(p.comp_by_name["p.A"], CompTypeId(2));
    assert_eq!(p.comp_by_name["p.B"], CompTypeId(128));
    for (name, id) in [("gone.X", 10), ("p.B", 127), ("p.A", 1), ("p.B", 129)] {
        layout.insert(name.into(), CompTypeId(id));
        assert!(cache.get_or_compile_inherited(&docs, &layout).is_err());
        layout.remove(name);
        let mut full = p.comp_by_name.clone();
        if name == "gone.X" {
            full.remove("p.A");
        }
        full.insert(name.into(), CompTypeId(id));
        assert!(cache.get_or_compile_inherited(&docs, &full).is_err());
    }
}
