use super::*;

fn run(g: &Graph, spec: &GraphOpSpec, meter: &mut BudgetMeter) -> ComputeResult {
    g.execute(
        spec,
        &[(node("a"), Some(Int(100)))],
        meter,
        &mut ReadTracker::default(),
    )
    .unwrap()
}

#[test]
fn every_exhausted_budget_kind_returns_a_structured_partial_result() {
    use BudgetKind::*;
    let g = Graph::new(&[("ab", "a", "b", 1, 100), ("ac", "a", "c", 1, 100)]);
    for kind in [VmOps, Scans, Hops, Frontier, Nodes, Steps, Bytes] {
        let mut limit = BudgetLimit::default();
        match kind {
            VmOps => limit.max_vm_ops = 1,
            Scans => limit.max_scans = 1,
            Hops => limit.max_hops = 0,
            Frontier => limit.max_frontier = 1,
            Nodes => limit.max_nodes = 1,
            Steps => limit.max_steps = 0,
            Bytes => limit.max_bytes = 0,
        }
        for spec in [
            shortest(),
            propagate(PropagateMerge::MaxStrength, CyclePolicy::NoRevisitNode),
        ] {
            let mut meter = BudgetMeter::new(limit);
            let result = run(&g, &spec, &mut meter);
            assert!(!result.complete);
            assert_eq!(result.truncated_by, Some(kind));
            assert_eq!(meter.limit, limit);
            assert_eq!(result.items.len(), usize::from(kind != Bytes));
        }
    }
}

#[test]
fn local_allowance_is_relative_and_outer_budget_is_never_reset() {
    let g = Graph::new(&[("ab", "a", "b", 1, 0), ("ac", "a", "c", 1, 0)]);
    let outer = BudgetLimit {
        max_scans: 6,
        ..Default::default()
    };
    let mut meter = BudgetMeter::new(outer);
    meter.charge(BudgetKind::Scans, 4).unwrap();
    let mut spec = traverse(2);
    if let GraphOpSpec::Traverse { budget, .. } = &mut spec {
        budget.max_scans = 1;
    }
    let result = run(&g, &spec, &mut meter);
    assert_eq!(result.truncated_by, Some(BudgetKind::Scans));
    assert_eq!(meter.scans, 5);
    assert_eq!(meter.limit, outer);
    let result = run(&g, &neighbors(10), &mut meter);
    assert_eq!(result.truncated_by, Some(BudgetKind::Scans));
    assert_eq!(result.items.len(), 1);
    assert_eq!(result.items[0].entity, node("b"));
    assert_eq!(meter.scans, 6);
}

#[test]
fn depth_and_width_are_peaks_and_decrease_key_reuses_a_queue_slot() {
    let g = Graph::new(&[
        ("ab2", "a", "b", 3, 100),
        ("ab3", "a", "b", 2, 100),
        ("bc", "b", "c", 1, 100),
        ("cd", "c", "d", 1, 100),
    ]);
    let limit = BudgetLimit {
        max_hops: 3,
        max_frontier: 1,
        ..Default::default()
    };
    for spec in [shortest(), traverse(3)] {
        let result = run(&g, &spec, &mut BudgetMeter::new(limit));
        assert!(result.complete);
        assert_eq!(at(&result, "d").depth, 3);
    }
    let chain = Graph::new(&[
        ("ab", "a", "b", 1, 100),
        ("bc", "b", "c", 1, 100),
        ("cd", "c", "d", 1, 100),
    ]);
    let result = run(
        &chain,
        &propagate(PropagateMerge::MaxStrength, CyclePolicy::NoRevisitEdge),
        &mut BudgetMeter::new(limit),
    );
    assert!(result.complete);
    assert_eq!(at(&result, "d").depth, 3);
}

#[test]
fn larger_replacements_must_fit_before_overwriting_the_old_arrival() {
    let mut g = Graph::new(&[
        ("x", "a", "b", 1, 30),
        ("first", "a", "c", 1, 100),
        ("longer-edge-id", "c", "b", 1, 80),
    ]);
    let spec = propagate(PropagateMerge::MaxStrength, CyclePolicy::NoRevisitNode);
    let mut meter = BudgetMeter::new(Default::default());
    g.set("longer-edge-id", "factor", Int(0));
    let prefix = run(&g, &spec, &mut meter);
    assert!(prefix.complete);
    g.set("longer-edge-id", "factor", Int(80));
    let mut capped = BudgetMeter::new(BudgetLimit {
        max_bytes: meter.bytes,
        ..Default::default()
    });
    let result = run(&g, &spec, &mut capped);
    assert_eq!(result.truncated_by, Some(BudgetKind::Bytes));
    assert_eq!(result.items, prefix.items);
    assert_eq!(at(&result, "b").score, Some(Int(30)));
}

#[test]
fn truncated_scans_have_stable_hits_and_read_dependencies() {
    let mut g = Graph::new(&[("z", "a", "b", 1, 100), ("a", "a", "b", 1, 100)]);
    let observe = |g: &Graph| {
        let mut meter = BudgetMeter::new(BudgetLimit {
            max_scans: 1,
            ..Default::default()
        });
        let mut tracker = ReadTracker::default();
        let result = g
            .execute(
                &neighbors(2),
                &[(node("a"), None)],
                &mut meter,
                &mut tracker,
            )
            .unwrap();
        assert_eq!(result.truncated_by, Some(BudgetKind::Scans));
        assert_eq!(result.items[0].via_edge, Some(edge("a")));
        assert!(!tracker.entities.contains(&(edge("z"), None)));
        (result, tracker.entities, tracker.adj_scans, meter.bytes)
    };
    let expected = observe(&g);
    g.links.reverse();
    assert_eq!(observe(&g), expected);
}

#[test]
fn invalid_predicates_propagate_errors_and_restore_the_shared_limit() {
    let g = Graph::new(&[("ab", "a", "b", 1, 0)]);
    let mut spec = traverse(2);
    if let GraphOpSpec::Traverse {
        budget, edge_guard, ..
    } = &mut spec
    {
        budget.max_vm_ops = 4;
        *edge_guard = Some(COST);
    }
    let mut meter = BudgetMeter::new(Default::default());
    let err = g
        .execute(
            &spec,
            &[(node("a"), None)],
            &mut meter,
            &mut ReadTracker::default(),
        )
        .unwrap_err();
    assert_eq!(err.code, ErrorCode::SchemaInvalid);
    assert_eq!(meter.limit, BudgetLimit::default());
    assert_eq!(meter.vm_ops, 3);
}
