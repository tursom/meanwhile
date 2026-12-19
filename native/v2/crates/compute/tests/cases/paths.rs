use super::*;
use CyclePolicy::*;
use PropagateMerge::*;

#[test]
fn cheap_direct_path_and_strong_detour_have_different_winners() {
    let mut g = Graph::new(&[
        ("direct", "s", "t", 1, 30),
        ("first", "s", "x", 1, 100),
        ("last", "x", "t", 1, 80),
        ("tail", "t", "u", 1, 75),
    ]);
    let paths = g.run(&shortest(), &[(node("s"), None)]);
    let spec = propagate(MaxStrength, NoRevisitNode);
    let seeds = [(node("s"), Some(Int(100)))];
    let arrivals = g.run(&spec, &seeds);
    assert!(paths.complete && arrivals.complete);
    assert_eq!(
        *at(&paths, "t"),
        ComputeHit {
            entity: node("t"),
            depth: 1,
            score: Some(Int(1)),
            via_edge: Some(edge("direct"))
        }
    );
    assert_eq!(
        *at(&arrivals, "t"),
        ComputeHit {
            entity: node("t"),
            depth: 2,
            score: Some(Int(80)),
            via_edge: Some(edge("last"))
        }
    );
    assert_eq!(at(&arrivals, "u").score, Some(Int(60)));
    g.links.reverse();
    assert_eq!(paths, g.run(&shortest(), &[(node("s"), None)]));
    assert_eq!(arrivals, g.run(&spec, &seeds));
}

#[test]
fn dijkstra_relaxes_ties_and_traverses_non_targets_with_an_inclusive_cap() {
    let mut g = Graph::new(&[
        ("slow", "s", "t", 8, 0),
        ("sx", "s", "x", 1, 0),
        ("z", "x", "t", 2, 0),
        ("a", "x", "t", 2, 0),
        ("back", "t", "x", 0, 0),
        ("far", "t", "u", 1, 0),
    ]);
    g.fields.insert((node("t"), TAG), Null);
    g.fields.insert((node("u"), TAG), Null);
    let seeds = [(node("s"), Some(Int(1))), (node("x"), Some(Int(9)))];
    let result = g.run(&shortest(), &seeds);
    assert_eq!(at(&result, "t").score, Some(Int(4)));
    assert_eq!(at(&result, "t").via_edge, Some(edge("a")));
    assert_eq!(at(&result, "u").score, Some(Int(5)));
    let mut spec = shortest();
    if let GraphOpSpec::ShortestPath {
        target_filter,
        max_cost,
        ..
    } = &mut spec
    {
        *target_filter = Some(TAGGED);
        *max_cost = Some(Int(4));
    }
    let targets = g.run(&spec, &seeds);
    assert!(targets.complete);
    assert_eq!(targets.items, [at(&result, "t").clone()]);
}

#[test]
fn nonnegative_costs_require_one_numeric_domain_and_checked_addition() {
    let mut g = Graph::new(&[("1", "a", "b", 0, 0), ("2", "b", "c", 0, 0)]);
    let seeds = [(node("a"), None)];
    let float = |v| Float(meanwhile_model::FiniteF64::new(v).unwrap());
    for (x, y) in [
        (float(1.0), Int(0)),
        (float(1.0), float(-0.25)),
        (float(f64::MAX), float(f64::MAX)),
        (Int(0), Int(-1)),
        (Int(i64::MAX), Int(1)),
        (Int(1), Bool(true)),
        (Int(0), Decimal("0.1".parse().unwrap())),
    ] {
        g.set("1", "cost", x);
        g.set("2", "cost", y);
        assert_eq!(
            g.execute(
                &shortest(),
                &seeds,
                &mut BudgetMeter::new(Default::default()),
                &mut ReadTracker::default()
            )
            .unwrap_err()
            .code,
            ErrorCode::SchemaInvalid
        );
    }
    g.set("1", "cost", Decimal("0.2".parse().unwrap()));
    assert_eq!(
        at(&g.run(&shortest(), &seeds), "c").score,
        Some(Decimal("0.3".parse().unwrap()))
    );
    g.set("1", "cost", float(0.25));
    g.set("2", "cost", float(0.5));
    assert_eq!(
        at(&g.run(&shortest(), &seeds), "c").score,
        Some(float(0.75))
    );
}

#[test]
fn rounding_occurs_on_each_hop_before_thresholding() {
    let g = Graph::new(&[("1", "a", "b", 1, 50), ("2", "b", "c", 1, 70)]);
    // floor(floor(3 * .5) * .7) = 0, but floor(3 * .5 * .7) = 1.
    let result = g.run(
        &propagate(MaxStrength, NoRevisitNode),
        &[(node("a"), Some(Int(3)))],
    );
    assert_eq!(at(&result, "b").score, Some(Int(1)));
    assert_eq!(result.items.len(), 2);
}

#[test]
fn a_weaker_arrival_with_a_different_history_can_win_downstream() {
    let g = Graph::new(&[
        ("sa", "s", "a", 1, 100),
        ("ax", "a", "x", 1, 100),
        ("sb", "s", "b", 1, 80),
        ("bx", "b", "x", 1, 100),
        ("xa", "x", "a", 1, 200),
    ]);
    let seeds = [(node("s"), Some(Int(100)))];
    let result = g.run(&propagate(MaxStrength, NoRevisitNode), &seeds);
    assert_eq!(at(&result, "x").score, Some(Int(100)));
    assert_eq!(at(&result, "a").score, Some(Int(160)));
    let all = g.run(&propagate(MultiLabel, NoRevisitNode), &seeds);
    assert_eq!(
        all.items.iter().filter(|h| h.entity == node("x")).count(),
        2
    );
}

#[test]
fn cycle_policies_bound_different_sets_of_walks() {
    let g = Graph::new(&[("ab", "a", "b", 1, 100), ("ba", "b", "a", 1, 100)]);
    for (policy, count, truncated) in [
        (NoRevisitNode, 2, None),
        (NoRevisitEdge, 3, None),
        (AllowBounded, 5, Some(BudgetKind::Hops)),
    ] {
        let mut budget = BudgetMeter::new(BudgetLimit {
            max_hops: 4,
            max_frontier: 1,
            ..Default::default()
        });
        let result = g
            .execute(
                &propagate(MultiLabel, policy),
                &[(node("a"), Some(Int(10)))],
                &mut budget,
                &mut ReadTracker::default(),
            )
            .unwrap();
        assert_eq!(result.items.len(), count);
        assert_eq!(result.truncated_by, truncated);
        assert_eq!(result.complete, truncated.is_none());
        assert_eq!(budget.nodes, 2);
    }
}

#[test]
fn min_cost_merges_smaller_arrivals_and_threshold_is_a_ceiling() {
    let g = Graph::new(&[
        ("ab", "a", "b", 4, 0),
        ("ac", "a", "c", 2, 0),
        ("cb", "c", "b", 1, 0),
        ("bd", "b", "d", 2, 0),
    ]);
    let mut spec = propagate(MinCost, NoRevisitEdge);
    if let GraphOpSpec::Propagate {
        threshold,
        hop_step,
        ..
    } = &mut spec
    {
        *threshold = Int(4);
        *hop_step = PLUS;
    }
    let result = g.run(&spec, &[(node("a"), None)]);
    assert_eq!(at(&result, "b").score, Some(Int(3)));
    assert_eq!(result.items.len(), 3);
}

#[test]
fn all_small_directed_graphs_match_reference_distances() {
    // Exhaust every directed edge subset on three vertices, including zero costs.
    let arcs = [
        ("1", "a", "b", 4, 0),
        ("2", "b", "a", 1, 0),
        ("3", "a", "c", 1, 0),
        ("4", "c", "a", 2, 0),
        ("5", "b", "c", 0, 0),
        ("6", "c", "b", 1, 0),
    ];
    for mask in 0..64 {
        let rows: Vec<_> = arcs
            .iter()
            .enumerate()
            .filter(|(i, _)| mask & (1 << i) != 0)
            .map(|(_, row)| *row)
            .collect();
        let mut g = Graph::new(&rows);
        for seed in ["a", "b", "c"] {
            g.nodes.insert(node(seed));
            let mut expected = BTreeMap::from([(node(seed), 0)]);
            for _ in 0..2 {
                for &(_, from, to, cost, _) in &rows {
                    if let Some(&base) = expected.get(&node(from)) {
                        let prev = expected.entry(node(to)).or_insert(i64::MAX);
                        *prev = (*prev).min(base + cost);
                    }
                }
            }
            let result = g.run(&shortest(), &[(node(seed), None)]);
            assert!(result.complete);
            assert_eq!(result.items.len(), expected.len());
            for hit in result.items {
                assert_eq!(hit.score, Some(Int(expected[&hit.entity])));
            }
        }
    }
}
