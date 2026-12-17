use super::*;

fn aggregate(reducer: AggregateKind, value_expr: u32, limit: u32) -> GraphOpSpec {
    GraphOpSpec::Aggregate {
        direction: Direction::Outgoing,
        edge_filter: EdgeFilter::default(),
        edge_guard: None,
        value_expr,
        reducer,
        limit,
    }
}

#[test]
fn parallel_edges_survive_in_logical_order_with_stable_prefixes() {
    let mut g = Graph::new(&[
        ("2", "a", "b", 1, 0),
        ("0", "a", "c", 1, 0),
        ("1", "a", "b", 1, 0),
    ]);
    let seeds = [(node("a"), None)];
    for limit in 0..=4 {
        let spec = neighbors(limit);
        let result = g.run(&spec, &seeds);
        assert!(result.complete);
        assert_eq!(
            result
                .items
                .iter()
                .map(|h| h.via_edge.clone().unwrap())
                .collect::<Vec<_>>(),
            [edge("1"), edge("2"), edge("0")][..(limit as usize).min(3)]
        );
        g.links.reverse();
        assert_eq!(g.run(&spec, &seeds), result);
    }
}

#[test]
fn both_directions_deduplicate_a_self_loop_and_apply_both_masks() {
    let mut g = Graph::new(&[
        ("in", "b", "a", 1, 0),
        ("loop", "a", "a", 1, 0),
        ("out", "a", "c", 1, 0),
        ("skip", "a", "d", 1, 0),
    ]);
    for e in &mut g.links[..3] {
        e.comp_bitset.insert(TAG);
    }
    let spec = GraphOpSpec::Neighbors {
        direction: Direction::Both,
        edge_filter: EdgeFilter {
            required_all: bits(&[DATA]),
            required_any: Some(bits(&[TAG, CompTypeId(3)])),
            primary_comp: Some(DATA),
        },
        edge_guard: None,
        node_filter: None,
        limit: 12,
    };
    let mut tracker = ReadTracker::default();
    let mut budget = BudgetMeter::new(Default::default());
    let result = g
        .execute(&spec, &[(node("a"), None)], &mut budget, &mut tracker)
        .unwrap();
    assert_eq!(
        result
            .items
            .iter()
            .map(|h| h.entity.clone())
            .collect::<Vec<_>>(),
        [node("a"), node("b"), node("c")]
    );
    assert_eq!(budget.scans, 3);
    assert!(tracker
        .adj_scans
        .contains(&(node("a"), Direction::Both, Some(DATA))));
}

#[test]
fn vm_reads_rejected_edges_and_short_circuits_node_tests() {
    let mut g = Graph::new(&[
        ("ab", "a", "b", 1, 0),
        ("ac", "a", "c", 1, 0),
        ("ad", "a", "d", 1, 0),
    ]);
    g.set("ab", "pass", Bool(false));
    g.fields.insert((node("d"), TAG), Null);
    let spec = GraphOpSpec::Neighbors {
        direction: Direction::Outgoing,
        edge_filter: Default::default(),
        edge_guard: Some(GUARD),
        node_filter: Some(TAGGED),
        limit: 1,
    };
    let mut tracker = ReadTracker::default();
    let mut budget = BudgetMeter::new(Default::default());
    let result = g
        .execute(&spec, &[(node("a"), None)], &mut budget, &mut tracker)
        .unwrap();
    assert_eq!(result.items.len(), 1);
    assert_eq!(result.items[0].entity, node("d"));
    assert!(tracker.entities.contains(&(edge("ab"), None)));
    assert!(tracker.entities.contains(&(edge("ab"), Some(DATA))));
    assert!(!tracker.entities.contains(&(node("b"), Some(TAG))));
    assert!(tracker.entities.contains(&(node("c"), Some(TAG))));
    assert_eq!((budget.scans, budget.vm_ops), (3, 15));
}

#[test]
fn seven_reducers_are_independent_per_seed_including_empty_neighborhoods() {
    use AggregateKind::*;
    let mut g = Graph::new(&[("1", "a", "b", 7, 0), ("2", "a", "b", 3, 0)]);
    g.set("1", "pass", Bool(false));
    let seeds = [(node("b"), None), (node("a"), None)];
    for (kind, expr, expected, empty) in [
        (Sum, COST, Int(10), Int(0)),
        (Min, COST, Int(3), Null),
        (Max, COST, Int(7), Null),
        (Count, COST, Int(2), Int(0)),
        (Any, GUARD, Bool(true), Bool(false)),
        (All, GUARD, Bool(false), Bool(true)),
        (Exists, GUARD, Bool(true), Bool(false)),
    ] {
        let result = g.run(&aggregate(kind, expr, 20), &seeds);
        assert!(result.complete);
        assert_eq!(result.items.len(), 2);
        assert_eq!(at(&result, "a").score, Some(expected));
        assert_eq!(at(&result, "b").score, Some(empty));
        assert!(result
            .items
            .iter()
            .all(|hit| hit.depth == 0 && hit.via_edge.is_none()));
    }
    assert_eq!(
        g.run(&aggregate(Sum, COST, 1), &seeds).items[0].score,
        Some(Int(7))
    );
    assert_eq!(
        g.run(&aggregate(Sum, COST, 0), &seeds).items[0].score,
        Some(Int(0))
    );
}

#[test]
fn decimal_sum_is_exact_and_invalid_inputs_do_not_fall_back_to_storage_order() {
    let mut g = Graph::new(&[("1", "a", "b", 7, 0), ("2", "a", "b", 3, 0)]);
    let seeds = [(node("a"), None)];
    g.set("1", "cost", Decimal("0.1".parse().unwrap()));
    g.set("2", "cost", Decimal("0.2".parse().unwrap()));
    let sum = aggregate(AggregateKind::Sum, COST, 2);
    assert_eq!(
        g.run(&sum, &seeds).items[0].score,
        Some(Decimal("0.3".parse().unwrap()))
    );
    g.set("2", "cost", Int(1));
    for spec in [
        &sum,
        &aggregate(AggregateKind::Max, COST, 2),
        &aggregate(AggregateKind::Any, COST, 2),
        &aggregate(AggregateKind::Min, 99, 2),
    ] {
        let err = g
            .execute(
                spec,
                &seeds,
                &mut BudgetMeter::new(Default::default()),
                &mut ReadTracker::default(),
            )
            .unwrap_err();
        assert_eq!(err.code, ErrorCode::SchemaInvalid);
    }
    g.set("1", "cost", Int(i64::MAX));
    assert!(g
        .execute(
            &sum,
            &seeds,
            &mut BudgetMeter::new(Default::default()),
            &mut ReadTracker::default()
        )
        .is_err());
}
