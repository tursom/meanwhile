use super::*;
use crate::eval::eval;
use meanwhile_blueprint::{AggregateKind, SlotRef};

fn items(v: &View<'_>, seed: Option<(EntityRef, Direction)>, comp: CompTypeId) -> Vec<EntityRef> {
    let mut result = vec![];
    v.visit_collection(seed, comp, true, &mut |item| {
        result.push(item.clone());
        Ok(false)
    })
    .unwrap();
    result
}

#[test]
fn nodes_merge_creates_edits_and_deletes_before_authorization() {
    let mut data = Data::default();
    for (id, tag) in [("b", "ok"), ("d", "no"), ("f", "ok"), ("g", "ok")] {
        data.add(node(id, META, label(tag)));
    }
    data.add(node("e", PRIVATE, fields([])));
    let mut working = WorkingSetOverlay::new();
    for id in ["z", "a", "c"] {
        working.created.insert(node_ref(id), Created::Node);
    }
    for id in ["z", "a", "c", "d", "e"] {
        working
            .components
            .insert(node_ref(id), [(META, label("ok"))].into());
    }
    working
        .components
        .insert(node_ref("f"), [(META, label("no"))].into());
    working.deleted.extend([node_ref("c"), node_ref("g")]);
    let mut auth = token();
    let grant = auth.scope_grants.get_mut(&scope("a")).unwrap();
    grant.allowed_tags = Some([("label".into(), ["ok".into()].into())].into());
    grant.redacted_fields.insert(META, ["label".into()].into());
    let mut partial = grant.clone();
    partial.hidden_comps.insert(META);
    auth.scope_grants.insert(scope("hidden"), partial); // must not even open
    let packs = packs();
    let v = view(&data, &packs, &auth, &working, &[]).unwrap();
    assert_eq!(
        items(&v, None, META),
        ["a", "b", "d", "e", "z"].map(node_ref)
    );
}

#[test]
fn only_a_requested_stop_can_hide_a_later_snapshot_failure() {
    let mut data = Data {
        fail_after_nodes: true,
        ..Default::default()
    };
    data.add(node("x", META, label("ok")));
    data.add(node("y", META, label("ok")));
    let packs = packs();
    let auth = token();
    let working = WorkingSetOverlay::new();
    let v = view(&data, &packs, &auth, &working, &[]).unwrap();
    v.visit_collection(None, META, true, &mut |id| {
        assert_eq!(id, &node_ref("x"));
        Ok(true)
    })
    .unwrap();
    assert_eq!(data.node_reads.load(Relaxed), 1);
    let err = v
        .visit_collection(None, META, true, &mut |_| Ok(false))
        .unwrap_err();
    assert_eq!(err.code, ErrorCode::StorageCorrupt);
}

#[test]
fn relation_visits_one_peer_per_visible_edge_including_loops_and_new_memberships() {
    let mut data = Data::default();
    for id in ["x", "y", "z"] {
        data.add(node(id, META, label("ok")));
    }
    data.add(node("hidden", PRIVATE, label("ok")));
    for (id, from, to) in [
        ("1", "x", "y"),
        ("2", "x", "y"),
        ("3", "z", "x"),
        ("4", "x", "x"),
        ("5", "x", "hidden"),
        ("6", "x", "y"),
    ] {
        data.link(edge(id, from, to, LINK, label("ok")));
    }
    data.link(edge("7", "x", "z", PRIVATE, fields([])));
    let mut working = WorkingSetOverlay::new();
    working.deleted.insert(edge_ref("6"));
    let (src, dst) = (NodeId("x".into()), NodeId("z".into()));
    for id in ["7", "8"] {
        working.track_edge(&scope("a"), &edge_ref(id), &src, &dst);
        working
            .components
            .insert(edge_ref(id), [(LINK, label("ok"))].into());
    }
    working
        .created
        .insert(edge_ref("8"), Created::Edge { src, dst });
    let mut packs = packs();
    let auth = token();
    let v = view(&data, &packs, &auth, &working, &[]).unwrap();
    let peers = |dir| items(&v, Some((node_ref("x"), dir)), LINK);
    assert_eq!(peers(Direction::Incoming), ["z", "x"].map(node_ref));
    assert_eq!(
        peers(Direction::Outgoing),
        ["y", "y", "x", "z", "z"].map(node_ref)
    );
    assert_eq!(
        peers(Direction::Both),
        ["y", "y", "z", "x", "z", "z"].map(node_ref)
    );
    let seed = Some((node_ref("x"), Direction::Outgoing));
    let failure = KernelError::new(ErrorCode::BudgetExceeded, "stop");
    assert_eq!(
        v.visit_collection(seed.clone(), LINK, true, &mut |_| Err(failure.clone())),
        Err(failure)
    );
    packs.comp_schemas.get_mut(&LINK).unwrap().edge_index = false;
    let v = view(&data, &packs, &auth, &working, &[]).unwrap();
    assert_eq!(
        v.visit_collection(seed, LINK, true, &mut |_| panic!())
            .unwrap_err()
            .code,
        ErrorCode::SchemaInvalid
    );
}

#[test]
fn overlay_nodes_and_anchor_peers_use_their_own_authority() {
    let mut data = Data::default();
    data.add(node("x", META, label("ok")));
    let packs = packs();
    let mut auth = token();
    let mut grant = auth.scope_grants[&scope("a")].clone();
    grant.allowed_tags = Some([("label".into(), ["ok".into()].into())].into());
    auth.scope_grants.insert(scope("b"), grant);
    let mut overlay = batch();
    overlay.authority_scope = scope("b");
    overlay.nodes[1] = node("y", TEMP, label("no"));
    let overlays = [overlay];
    let working = WorkingSetOverlay::new();
    let v = view(&data, &packs, &auth, &working, &overlays).unwrap();
    assert_eq!(items(&v, None, TEMP), [local("x")]);
    assert_eq!(
        items(&v, Some((node_ref("x"), Direction::Both)), TEMP_LINK),
        [local("x")]
    );
    assert_eq!(
        items(&v, Some((local("x"), Direction::Outgoing)), TEMP_LINK),
        [node_ref("x")]
    );
    auth.scope_grants
        .get_mut(&scope("b"))
        .unwrap()
        .hidden_comps
        .insert(TEMP_LINK);
    let v = view(&data, &packs, &auth, &working, &overlays).unwrap();
    assert!(items(&v, Some((node_ref("x"), Direction::Incoming)), TEMP_LINK).is_empty());
}

#[test]
fn vm_bills_visible_items_and_reads_only_merged_redacted_fields() {
    use ExprOp::*;
    let mut data = Data::default();
    let amount = |n| fields([("amount", Value::Int(n))]);
    data.add(node("x", META, amount(2)));
    data.add(node("y", META, amount(3)));
    data.add(node("other", PRIVATE, amount(7)));
    let mut working = WorkingSetOverlay::new();
    working
        .components
        .insert(node_ref("x"), [(META, amount(10))].into());
    let mut packs = packs();
    let r = Reg(0);
    packs.expr_plans.push(ExprPlan {
        ops: vec![
            Collect {
                dst: r,
                source: None,
                component: META,
                reducer: AggregateKind::Sum,
                initial: Value::Int(0),
                project: 3,
                resume: 6,
            },
            LoadConst(r, Value::Bool(true)),
            Return(r),
            LoadSlot(r, SlotRef::CollectionItem),
            GetField(r, r, META, 0),
            Return(r),
            Return(r),
        ],
        fields: vec!["amount".into()],
        max_ops: 7,
    });
    let run = |auth: &AuthorityToken, max_nodes, max_scans| {
        let graph = view(&data, &packs, auth, &working, &[]).unwrap();
        let mut budget = BudgetMeter::new(BudgetLimit {
            max_nodes,
            max_scans,
            ..Default::default()
        });
        eval(&packs, &graph, &mut budget, 0, &[], &[], None, None)
    };
    let mut auth = token();
    assert_eq!(run(&auth, 2, 2), Ok(Value::Int(13)));
    for (nodes, scans) in [(1, 2), (2, 1)] {
        assert_eq!(
            run(&auth, nodes, scans).unwrap_err().code,
            ErrorCode::BudgetExceeded
        );
    }
    auth.scope_grants
        .get_mut(&scope("a"))
        .unwrap()
        .redacted_fields
        .insert(META, ["amount".into()].into());
    assert_eq!(run(&auth, 2, 2).unwrap_err().code, ErrorCode::NotFound);
    auth.scope_grants
        .get_mut(&scope("a"))
        .unwrap()
        .hidden_comps
        .insert(META);
    assert_eq!(run(&auth, 0, 0), Ok(Value::Int(0)));
}

#[test]
fn local_index_plans_reject_collection_ops_even_in_dead_code() {
    use ExprOp::*;
    let data = Data::default(); // opening the index is a test failure
    let auth = token();
    let working = WorkingSetOverlay::new();
    let r = Reg(0);
    for op in [
        LoadSlot(r, SlotRef::CollectionItem),
        Collect {
            dst: r,
            source: None,
            component: META,
            reducer: AggregateKind::Exists,
            initial: Value::Bool(false),
            project: 5,
            resume: 5,
        },
    ] {
        let mut packs = packs();
        packs.expr_plans.push(ExprPlan {
            ops: vec![LoadConst(r, Value::Bool(true)), Return(r), op],
            fields: vec![],
            max_ops: 3,
        });
        packs.indexes.get_mut("ordered").unwrap().filter_expr = Some(0);
        let graph = view(&data, &packs, &auth, &working, &[]).unwrap();
        assert!(graph
            .read_ordered_entries(&scope("a"), "ordered", &[])
            .unwrap()
            .is_empty());
        let mut rows = vec![];
        let err = crate::rebuild_index_rows(
            &packs,
            &data,
            &node_ref("x"),
            &[(META, label("ok"))].into(),
            &mut rows,
        )
        .unwrap_err();
        assert_eq!(err.code, ErrorCode::SchemaInvalid);
        assert!(rows.is_empty());
    }
}
