use super::*;

#[test]
fn reverse_anchors_retain_ephemeral_identity_and_collect_unresolved_refs_once() {
    let mut g = Graph::new(&[("ab", "a", "b", 1, 0), ("bc", "b", "c", 1, 0)]);
    let overlay = EntityRef::Ephemeral {
        overlay: OverlayId(2),
        id: EntityId::Node(NodeId("b".into())),
    };
    g.nodes.insert(overlay.clone());
    g.links[0].src = overlay.clone();
    g.fields.insert(
        (overlay.clone(), TAG),
        Map(BTreeMap::from([("key".into(), Str("z".into()))])),
    );
    g.fields.insert(
        (node("b"), TAG),
        Map(BTreeMap::from([(
            "key".into(),
            List(vec![Str("z".into()), Str("a".into())]),
        )])),
    );
    let spec = GraphOpSpec::Traverse {
        direction: Direction::Incoming,
        edge_filter: Default::default(),
        edge_guard: None,
        node_filter: None,
        overlay_ref_comp: Some((TAG, "key".into())),
        max_depth: 2,
        budget: Default::default(),
    };
    let mut tracker = ReadTracker::default();
    let result = g
        .execute(
            &spec,
            &[(node("c"), None)],
            &mut BudgetMeter::new(Default::default()),
            &mut tracker,
        )
        .unwrap();
    assert!(!result.complete);
    assert_eq!(result.truncated_by, None);
    assert_eq!(result.pending_overlay_refs, ["a", "z"]);
    assert_eq!(result.items.len(), 3);
    assert_eq!(at(&result, "b").depth, 1);
    assert_eq!(result.items[2].entity, overlay);
    assert_eq!(result.items[2].depth, 2);
    assert!(tracker.entities.contains(&(overlay.clone(), Some(TAG))));
    assert!(!tracker
        .adj_scans
        .contains(&(overlay, Direction::Incoming, None)));
}

#[test]
fn bounded_traversal_uses_minimum_depth_and_prunes_filtered_branches() {
    let mut g = Graph::new(&[
        ("ac", "a", "c", 1, 0),
        ("ab", "a", "b", 1, 0),
        ("bc", "b", "c", 1, 0),
        ("ca", "c", "a", 1, 0),
        ("cd", "c", "d", 1, 0),
    ]);
    let seeds = [(node("a"), None), (node("a"), None)];
    for (depth, count) in [(0, 1), (1, 3), (2, 4), (15, 4)] {
        let result = g.run(&traverse(depth), &seeds);
        assert!(result.complete);
        assert_eq!(result.items.len(), count);
        if depth > 0 {
            assert_eq!(at(&result, "c").via_edge, Some(edge("ac")));
        }
    }
    g.fields.insert((node("b"), TAG), Null);
    g.fields.insert((node("d"), TAG), Null);
    let mut spec = traverse(10);
    if let GraphOpSpec::Traverse { node_filter, .. } = &mut spec {
        *node_filter = Some(TAGGED);
    }
    let result = g.run(&spec, &seeds);
    assert_eq!(result.items.len(), 2);
    assert_eq!(result.items[1].entity, node("b"));
}

#[test]
fn unavailable_seeds_leak_neither_hits_nor_charges() {
    let g = Graph::default();
    for spec in [
        traverse(2),
        shortest(),
        neighbors(3),
        propagate(PropagateMerge::MaxStrength, CyclePolicy::AllowBounded),
    ] {
        let mut meter = BudgetMeter::new(Default::default());
        let mut tracker = ReadTracker::default();
        let result = g
            .execute(
                &spec,
                &[(node("hidden"), Some(Int(5)))],
                &mut meter,
                &mut tracker,
            )
            .unwrap();
        assert!(result.complete && result.items.is_empty());
        assert!(tracker.entities.is_empty() && tracker.adj_scans.is_empty());
        assert_eq!(
            (
                meter.nodes,
                meter.scans,
                meter.steps,
                meter.bytes,
                meter.vm_ops
            ),
            (0, 0, 0, 0, 0)
        );
    }
}
