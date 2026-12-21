mod collections;
mod relations;

use super::*;
use crate::AnchorEdge;
use meanwhile_blueprint::{
    CompiledCompSchema, CompiledIndexSpec, CompiledSearchSpec, ExprOp, ExprPlan, FieldSchema, Reg,
    TargetKind,
};
use meanwhile_compute::{ComputeResult, OperatorRegistry, ReadTracker};
use meanwhile_index::{Bound, IndexEngine, IndexPageReader};
use meanwhile_model::{BudgetLimit, EdgeId, Generation, IndexHit, OverlayId, Purpose, Revision};
use meanwhile_store::{
    AdjEntry, BridgeSpec, DeliveryRecord, MemoryBackend, PatchOp, Receipt, ScopedChangeSet,
    WorldStore,
};
use proptest::prelude::*;
use std::sync::atomic::{AtomicUsize, Ordering::Relaxed};

const META: CompTypeId = CompTypeId(1);
const LINK: CompTypeId = CompTypeId(2);
const PRIVATE: CompTypeId = CompTypeId(3);
const TEMP: CompTypeId = CompTypeId(4);
const TEMP_LINK: CompTypeId = CompTypeId(130);

fn scope(name: &str) -> ScopeId {
    ScopeId(name.into())
}
fn node_ref(id: &str) -> EntityRef {
    persistent_node(&scope("a"), &NodeId(id.into()))
}
fn edge_ref(id: &str) -> EntityRef {
    EntityRef::Persistent {
        scope: scope("a"),
        id: EntityId::Edge(EdgeId(id.into())),
    }
}
fn local(id: &str) -> EntityRef {
    EntityRef::Ephemeral {
        overlay: OverlayId(1),
        id: EntityId::Node(NodeId(id.into())),
    }
}
fn fields<const N: usize>(pairs: [(&str, Value); N]) -> Value {
    Value::Map(pairs.into_iter().map(|(k, v)| (k.into(), v)).collect())
}
fn label(tag: &str) -> Value {
    fields([("label", Value::Str(tag.into()))])
}
fn node(name: &str, comp: CompTypeId, value: Value) -> Node {
    Node {
        id: NodeId(name.into()),
        generation: Generation(1),
        components: BTreeMap::from([(comp, value)]),
    }
}
fn edge(name: &str, src: &str, dst: &str, comp: CompTypeId, value: Value) -> Edge {
    Edge {
        id: EdgeId(name.into()),
        src: NodeId(src.into()),
        dst: NodeId(dst.into()),
        generation: Generation(1),
        components: BTreeMap::from([(comp, value)]),
    }
}
fn token() -> AuthorityToken {
    let read = ScopeGrant {
        perms: [ActionPerm::Read].into(),
        hidden_comps: [PRIVATE].into(),
        ..ScopeGrant::default()
    };
    AuthorityToken {
        principal: "reader".into(),
        purpose: Purpose::UserQuery,
        auth_epoch: 1,
        scope_grants: [
            (scope("a"), read),
            (
                scope("no-read"),
                ScopeGrant {
                    perms: [ActionPerm::Write].into(),
                    ..Default::default()
                },
            ),
        ]
        .into(),
    }
}

fn packs() -> CompiledPackSet {
    let mut p = CompiledPackSet::default();
    for (id, target, ephemeral) in [
        (META, TargetKind::Node, false),
        (LINK, TargetKind::Edge, false),
        (TEMP, TargetKind::Node, true),
        (TEMP_LINK, TargetKind::Edge, true),
    ] {
        p.comp_schemas.insert(
            id,
            CompiledCompSchema {
                target,
                ephemeral,
                edge_index: target == TargetKind::Edge,
                role: Default::default(),
                fields: [(
                    "label".into(),
                    FieldSchema {
                        ty: "str".into(),
                        min: None,
                        max: None,
                        default: None,
                    },
                )]
                .into(),
                requires: vec![],
            },
        );
    }
    p.indexes.insert(
        "ordered".into(),
        CompiledIndexSpec {
            target_component: META,
            order_by: vec!["label".into()],
            filter_expr: None,
        },
    );
    p.search_indexes.insert(
        "text".into(),
        CompiledSearchSpec {
            target_component: META,
            fields: vec!["label".into()],
            analyzers: vec![],
            scope_partitioned: true,
        },
    );
    p
}

fn batch() -> EphemeralBatch {
    EphemeralBatch {
        overlay_id: OverlayId(1),
        authority_scope: scope("a"),
        nodes: vec![node("x", TEMP, label("ok")), node("y", TEMP, label("ok"))],
        edges: vec![edge("local", "x", "y", TEMP_LINK, label("ok"))],
        anchor_edges: vec![
            AnchorEdge {
                edge: edge("out", "x", "x", TEMP_LINK, label("ok")),
                src_ref: local("x"),
                dst_ref: node_ref("x"),
            },
            AnchorEdge {
                edge: edge("in", "x", "y", TEMP_LINK, label("ok")),
                src_ref: node_ref("x"),
                dst_ref: local("y"),
            },
        ],
    }
}

// Every physical read in this fixture goes through a tripwire, including
// version reads. Each adjacency page holds just one edge.
#[derive(Default)]
struct Data {
    node_reads: AtomicUsize,
    edge_reads: AtomicUsize,
    nodes: BTreeMap<NodeId, Node>,
    edges: BTreeMap<EdgeId, Edge>,
    hits: Vec<IndexHit>,
    documents: Vec<(EntityRef, String)>,
    indexes_open: bool,
    fail_after_nodes: bool,
}
impl Data {
    fn add(&mut self, n: Node) {
        self.nodes.insert(n.id.clone(), n);
    }
    fn link(&mut self, e: Edge) {
        self.edges.insert(e.id.clone(), e);
    }
}
impl Snapshot for Data {
    fn revision(&self) -> Revision {
        Revision(999)
    }
    fn locked_packs(&self) -> &[(String, u32, Hash32)] {
        &[]
    }
    fn bridges(&self) -> &[BridgeSpec] {
        &[]
    }
    fn visit_scope_entities(
        &self,
        s: &ScopeId,
        visit: &mut meanwhile_store::EntityVisitor<'_>,
    ) -> Result<(), KernelError> {
        assert_eq!(*s, scope("a"));
        for node in self.nodes.values() {
            visit(
                &persistent_node(s, &node.id),
                &node.components,
                node.generation.0,
            )?;
        }
        if self.fail_after_nodes {
            return Err(KernelError::new(
                ErrorCode::StorageCorrupt,
                "incomplete scan",
            ));
        }
        for edge in self.edges.values() {
            visit(&edge_ref(&edge.id.0), &edge.components, edge.generation.0)?;
        }
        Ok(())
    }
    fn scope_root_hash(&self, s: &ScopeId) -> Result<Option<Hash32>, KernelError> {
        Ok(match s.0.as_str() {
            "a" => Some(Hash32([7; 32])),
            "b" => Some(Hash32([2; 32])),
            "missing" => None,
            _ => panic!("unauthorized root"),
        })
    }
    fn read_node(&self, s: &ScopeId, id: &NodeId) -> Result<Option<Node>, KernelError> {
        assert_eq!(*s, scope("a"));
        self.node_reads.fetch_add(1, Relaxed);
        Ok(self.nodes.get(id).cloned())
    }
    fn read_edge(&self, s: &ScopeId, id: &EdgeId) -> Result<Option<Edge>, KernelError> {
        assert_eq!(*s, scope("a"));
        self.edge_reads.fetch_add(1, Relaxed);
        Ok(self.edges.get(id).cloned())
    }
    fn scan_adj(
        &self,
        s: &ScopeId,
        node: &NodeId,
        dir: Direction,
        comp: Option<CompTypeId>,
        page: u32,
    ) -> Result<(Vec<AdjEntry>, bool), KernelError> {
        assert_eq!(*s, scope("a"));
        let mut entries = self
            .edges
            .values()
            .filter(|e| comp.is_none_or(|c| e.components.contains_key(&c)))
            .filter(|e| {
                (dir != Direction::Incoming && &e.src == node)
                    || (dir != Direction::Outgoing && &e.dst == node)
            })
            .skip(page as usize);
        let rows = entries
            .next()
            .map(|e| {
                let mut bits = CompBitset::default();
                for c in e.components.keys() {
                    bits.insert(*c);
                }
                AdjEntry {
                    edge_id: e.id.clone(),
                    peer: if &e.src == node {
                        e.dst.clone()
                    } else {
                        e.src.clone()
                    },
                    generation: e.generation,
                    comp_bitset: bits,
                }
            })
            .into_iter()
            .collect();
        Ok((rows, entries.next().is_some()))
    }
    fn read_ordered_entries(
        &self,
        s: &ScopeId,
        _: &str,
        _: &[Value],
    ) -> Result<Vec<IndexHit>, KernelError> {
        assert!(self.indexes_open && *s == scope("a"));
        Ok(self.hits.clone())
    }
    fn read_search_documents(
        &self,
        s: &ScopeId,
        _: &str,
    ) -> Result<Vec<(EntityRef, String)>, KernelError> {
        assert!(self.indexes_open && *s == scope("a"));
        Ok(self.documents.clone())
    }
    fn read_inbox(&self, _: &ScopeId, _: u64, _: u32) -> Result<Vec<DeliveryRecord>, KernelError> {
        unreachable!()
    }
    fn read_audit(&self, _: &str) -> Result<Option<Value>, KernelError> {
        unreachable!()
    }
}

#[test]
fn directed_summary_checks_peers_and_both_uses_cached_bodies() {
    let mut data = Data::default();
    data.add(node("x", META, label("ok")));
    data.add(node("y", META, label("ok")));
    data.add(node("hidden", PRIVATE, label("no")));
    for peer in ["y", "hidden", "missing"] {
        data.link(edge(peer, "x", peer, LINK, label("ok")));
    }
    let packs = packs();
    let auth = token();
    let working = WorkingSetOverlay::new();
    let v = view(&data, &packs, &auth, &working, &[]).unwrap();
    for (start, dir) in [("x", Direction::Outgoing), ("y", Direction::Incoming)] {
        let edges = v
            .edges(node_ref(start), dir, &EdgeFilter::default())
            .unwrap();
        assert_eq!(edges.len(), 1);
        assert_eq!(edges[0].src, node_ref("x"));
        assert_eq!(edges[0].dst, node_ref("y"));
    }
    assert_eq!(data.edge_reads.load(Relaxed), 0);
    for _ in 0..2 {
        let edges = v
            .edges(node_ref("y"), Direction::Both, &EdgeFilter::default())
            .unwrap();
        assert_eq!(edges[0].src, node_ref("x"));
        assert_eq!(v.component(edge_ref("y"), LINK).unwrap(), Some(label("ok")));
        assert!(!v.visible(&node_ref("missing")).unwrap());
    }
    assert_eq!(data.node_reads.load(Relaxed), 4);
    assert_eq!(data.edge_reads.load(Relaxed), 1);
}

#[test]
fn overflow_and_hidden_components_require_full_edge_check_per_view() {
    let mut data = Data::default();
    data.add(node("x", META, label("ok")));
    let mut e = edge("loop", "x", "x", PRIVATE, label("no"));
    let high = CompTypeId(128);
    e.components.insert(high, label("ok"));
    data.link(e);
    let mut packs = packs();
    packs
        .comp_schemas
        .insert(high, packs.comp_schemas[&LINK].clone());
    let mut auth = token();
    let working = WorkingSetOverlay::new();
    for count in [1, 0] {
        let v = view(&data, &packs, &auth, &working, &[]).unwrap();
        let edges = v
            .edges(node_ref("x"), Direction::Outgoing, &EdgeFilter::default())
            .unwrap();
        assert_eq!(edges.len(), count);
        assert_eq!(v.visible(&edge_ref("loop")).unwrap(), count == 1);
        auth.scope_grants
            .get_mut(&scope("a"))
            .unwrap()
            .hidden_comps
            .insert(high);
    }
    assert_eq!(data.edge_reads.load(Relaxed), 2);
}

#[test]
fn unauthorized_partitions_never_open_even_through_an_anchor_or_reference() {
    let mut data = Data::default();
    let mut auth = token();
    for key in ["missing", "b"] {
        auth.scope_grants
            .insert(scope(key), auth.scope_grants[&scope("a")].clone());
    }
    let expected = Sha256::new()
        .chain_update([7; 32])
        .chain_update([2; 32])
        .finalize();
    assert_eq!(view_version(&data, &auth).unwrap(), Hash32(expected.into()));
    let packs = packs();
    let working = WorkingSetOverlay::new();
    for denied in [scope("no-read"), scope("absent")] {
        let target = persistent_node(&denied, &NodeId("x".into()));
        data.add(node(
            "x",
            META,
            fields([("ref", Value::Ref(target.clone()))]),
        ));
        let mut overlay = batch();
        overlay.anchor_edges[0].dst_ref = target.clone();
        let mut ignored = batch();
        ignored.authority_scope = denied.clone();
        ignored.nodes.clear(); // even malformed data is outside this view
        let batches = [ignored, overlay];
        let v = view(&data, &packs, &auth, &working, &batches).unwrap();
        assert_eq!(v.scopes(), [scope("a"), scope("b"), scope("missing")]);
        assert_eq!(v.scope(&target), None);
        assert_eq!(v.node(target.clone()).unwrap(), None);
        assert_eq!(v.component(node_ref("x"), META).unwrap(), Some(fields([])));
        assert_eq!(
            v.edge(EntityRef::Persistent {
                scope: denied.clone(),
                id: EntityId::Edge(EdgeId("z".into()))
            })
            .unwrap(),
            None
        );
        assert!(v
            .edges(target, Direction::Both, &EdgeFilter::default())
            .unwrap()
            .is_empty());
        assert_eq!(
            v.edges(local("x"), Direction::Both, &EdgeFilter::default())
                .unwrap()
                .len(),
            1
        );
        assert!(v
            .read_ordered_entries(&denied, "ordered", &[])
            .unwrap()
            .is_empty());
        assert!(v.read_search_documents(&denied, "text").unwrap().is_empty());
    }
}

#[test]
fn working_components_replace_whole_values_and_refs_do_not_recurse() {
    let mut data = Data::default();
    let packs = packs();
    let mut auth = token();
    let mut base = node("x", META, fields([("old", Value::Int(0))]));
    base.components.insert(PRIVATE, label("hidden"));
    base.components.insert(CompTypeId(9), label("keep"));
    data.add(base);
    data.add(node("y", PRIVATE, label("hidden")));
    data.link(edge("z", "x", "y", LINK, label("ok")));
    auth.scope_grants
        .get_mut(&scope("a"))
        .unwrap()
        .redacted_fields
        .insert(META, ["secret".into()].into());
    let self_ref = Value::Ref(node_ref("x"));
    let value = fields([
        ("secret", Value::Int(7)),
        (
            "links",
            Value::List(vec![
                Value::Ref(node_ref("y")),
                self_ref.clone(),
                fields([("edge", Value::Ref(edge_ref("z")))]),
            ]),
        ),
    ]);
    let working = WorkingSetOverlay {
        components: [(node_ref("x"), [(META, value)].into())].into(),
        ..Default::default()
    };
    let v = view(&data, &packs, &auth, &working, &[]).unwrap();
    let n = v.node(node_ref("x")).unwrap().unwrap();
    assert_eq!(n.components.len(), 2);
    assert_eq!(n.components[&CompTypeId(9)], label("keep"));
    assert_eq!(
        n.components[&META],
        fields([("links", Value::List(vec![self_ref, fields([])]))])
    );
    assert_eq!(v.component(node_ref("x"), PRIVATE).unwrap(), None);
    assert_eq!(
        v.node(node_ref("y")).unwrap(),
        v.node(node_ref("missing")).unwrap()
    );
    assert_eq!(v.component(edge_ref("z"), LINK).unwrap(), None);
}

fn neighbors(graph: &View<'_>, start: &str, budget: &mut BudgetMeter) -> ComputeResult {
    let spec = meanwhile_blueprint::GraphOpSpec::Neighbors {
        direction: Direction::Outgoing,
        edge_filter: EdgeFilter::default(),
        edge_guard: None,
        node_filter: None,
        limit: 5,
    };
    OperatorRegistry::with_builtins()
        .execute(
            &spec,
            &[(node_ref(start), None)],
            graph,
            graph.inner.packs,
            &mut ReadTracker::default(),
            budget,
        )
        .unwrap()
}

#[test]
fn working_edge_membership_and_authorization_change_together() {
    let mut data = Data::default();
    let packs = packs();
    let mut auth = token();
    auth.scope_grants.get_mut(&scope("a")).unwrap().allowed_tags =
        Some([("label".into(), ["ok".into()].into())].into());
    data.add(node("x", META, label("ok")));
    data.add(node("y", META, label("ok")));
    data.link(edge("new", "x", "y", PRIVATE, fields([])));
    data.link(edge("old", "x", "y", LINK, label("ok")));
    let mut working = WorkingSetOverlay {
        components: [
            (edge_ref("new"), [(LINK, label("ok"))].into()),
            (edge_ref("old"), [(LINK, label("no"))].into()),
        ]
        .into(),
        ..Default::default()
    };
    working.track_edge(
        &scope("a"),
        &edge_ref("new"),
        &NodeId("x".into()),
        &NodeId("y".into()),
    );
    let v = view(&data, &packs, &auth, &working, &[]).unwrap();
    let filter = EdgeFilter {
        primary_comp: Some(LINK),
        ..Default::default()
    };
    let adj = v
        .edges(node_ref("x"), Direction::Outgoing, &filter)
        .unwrap();
    assert_eq!(adj.len(), 1);
    assert_eq!(adj[0].edge, edge_ref("new"));
    assert!(adj[0].comp_bitset.contains(LINK));
    assert!(!v.visible(&edge_ref("old")).unwrap());
}

#[test]
fn endpoints_edge_tags_and_masks_are_checked_before_pagination_and_scoring() {
    let mut data = Data {
        indexes_open: true,
        ..Default::default()
    };
    let packs = packs();
    let mut auth = token();
    let g = auth.scope_grants.get_mut(&scope("a")).unwrap();
    g.allowed_tags = Some([("label".into(), ["ok".into()].into())].into());
    g.redacted_fields.insert(LINK, ["label".into()].into());
    for (id, tag) in [("x", "ok"), ("y", "ok"), ("hidden", "no")] {
        data.add(node(id, META, label(tag)));
    }
    data.add(node("absent", META, fields([])));
    data.link(edge("a", "x", "hidden", LINK, label("ok")));
    data.link(edge("b", "hidden", "x", LINK, label("ok")));
    data.link(edge("c", "x", "y", LINK, label("no")));
    data.link(edge("d", "x", "y", PRIVATE, label("ok")));
    for name in ["f", "e"] {
        let mut e = edge(name, "x", "y", LINK, label("ok"));
        e.components.insert(PRIVATE, fields([]));
        data.link(e);
    }
    data.hits = vec![
        IndexHit {
            entity: node_ref("hidden"),
            sort_key: vec![Value::Int(0)],
        },
        IndexHit {
            entity: node_ref("x"),
            sort_key: vec![Value::List(vec![Value::Ref(edge_ref("b"))])],
        },
        IndexHit {
            entity: node_ref("y"),
            sort_key: vec![Value::Int(2)],
        },
    ];
    data.documents = vec![
        (node_ref("hidden"), "ok ok ok".into()),
        (edge_ref("a"), "ok ok".into()),
        (node_ref("y"), "ok".into()),
    ];
    let working = WorkingSetOverlay::new();
    let v = view(&data, &packs, &auth, &working, &[]).unwrap();
    assert!(!v.visible(&node_ref("absent")).unwrap());
    for id in ["a", "b", "c", "d"] {
        assert_eq!(v.edge(edge_ref(id)).unwrap(), None);
    }
    assert_eq!(v.component(edge_ref("e"), LINK).unwrap(), Some(fields([])));
    let mut filter = EdgeFilter::default();
    let edges = v.edges(node_ref("x"), Direction::Both, &filter).unwrap();
    assert_eq!(
        edges.iter().map(|e| e.edge.clone()).collect::<Vec<_>>(),
        [edge_ref("e"), edge_ref("f")]
    );
    assert!(edges
        .iter()
        .all(|e| e.comp_bitset.contains(LINK) && !e.comp_bitset.contains(PRIVATE)));
    filter.required_all.insert(PRIVATE);
    assert!(v
        .edges(node_ref("x"), Direction::Both, &filter)
        .unwrap()
        .is_empty());
    let mut budget = BudgetMeter::new(BudgetLimit {
        max_scans: 1,
        ..Default::default()
    });
    let page = IndexEngine::index_range(
        &v,
        &v.scopes(),
        "ordered",
        &[],
        Bound::Unbounded,
        Bound::Unbounded,
        1,
        &mut budget,
    )
    .unwrap();
    assert!(page.complete);
    assert_eq!(page.hits, [data.hits[2].clone()]);
    assert_eq!(budget.scans, 1);
    let mut budget = BudgetMeter::new(BudgetLimit {
        max_scans: 2,
        max_nodes: 2,
        ..Default::default()
    });
    let result = neighbors(&v, "x", &mut budget);
    assert!(result.complete);
    assert_eq!(result.items.len(), 2);
    assert_eq!((budget.nodes, budget.scans), (2, 2));
    assert_eq!(
        v.read_search_documents(&scope("a"), "text").unwrap(),
        [(node_ref("y"), "ok".to_owned())]
    );
    for max_scans in [0, 1] {
        let mut budget = BudgetMeter::new(BudgetLimit {
            max_scans,
            ..Default::default()
        });
        let result = IndexEngine::text_search_with_analyzers(
            &v,
            &v.search_scopes("text"),
            "text",
            "ok",
            &[meanwhile_blueprint::AnalyzerKind::TokenBm25],
            1,
            &mut budget,
        )
        .unwrap();
        assert_eq!(budget.scans, max_scans);
        if max_scans == 0 {
            assert!(!result.complete && result.hits.is_empty());
            assert_eq!(result.truncated_by, Some(BudgetKind::Scans));
        } else {
            assert!(result.complete && result.truncated_by.is_none());
            assert_eq!(result.hits.len(), 1);
            assert_eq!(result.hits[0].entity, node_ref("y"));
        }
    }
}

#[test]
fn hidden_index_inputs_do_not_open_pages() {
    let data = Data::default();
    let working = WorkingSetOverlay::new();
    for hidden_comp in [true, false] {
        let mut packs = packs();
        let mut auth = token();
        let g = auth.scope_grants.get_mut(&scope("a")).unwrap();
        if hidden_comp {
            g.hidden_comps.insert(META);
        } else {
            g.redacted_fields.insert(META, ["label".into()].into());
        }
        packs.expr_plans.push(ExprPlan {
            ops: vec![ExprOp::GetField(Reg(1), Reg(0), META, 0)],
            max_ops: 1,
            fields: vec!["label".into()],
        });
        packs.indexes.insert(
            "filtered".into(),
            CompiledIndexSpec {
                target_component: LINK,
                filter_expr: Some(0),
                order_by: vec!["entity_id".into()],
            },
        );
        let v = view(&data, &packs, &auth, &working, &[]).unwrap();
        assert!(v.search_scopes("text").is_empty());
        assert!(v
            .read_search_documents(&scope("a"), "text")
            .unwrap()
            .is_empty());
        for index in ["ordered", "filtered", "unknown"] {
            assert!(v
                .read_ordered_entries(&scope("a"), index, &[])
                .unwrap()
                .is_empty());
        }
    }
}

#[test]
fn overlay_directions_and_budget_use_only_visible_nodes() {
    let mut data = Data::default();
    data.add(node("x", META, label("ok")));
    let packs = packs();
    let mut auth = token();
    let working = WorkingSetOverlay::new();
    auth.scope_grants.get_mut(&scope("a")).unwrap().allowed_tags =
        Some([("label".into(), ["ok".into()].into())].into());
    let mut overlay = batch();
    overlay.nodes.push(node("h", TEMP, label("no")));
    overlay
        .edges
        .push(edge("hidden", "x", "h", TEMP_LINK, label("ok")));
    let batches = [overlay];
    let v = view(&data, &packs, &auth, &working, &batches).unwrap();
    let mut budget = BudgetMeter::new(BudgetLimit {
        max_nodes: 2,
        ..Default::default()
    });
    v.charge_overlays(&mut budget).unwrap();
    assert_eq!((budget.nodes, budget.scans, budget.bytes), (2, 0, 0));
    let mut tight = BudgetMeter::new(BudgetLimit {
        max_nodes: 1,
        ..Default::default()
    });
    assert_eq!(
        v.charge_overlays(&mut tight).unwrap_err().code,
        ErrorCode::BudgetExceeded
    );
    let filter = EdgeFilter {
        primary_comp: Some(TEMP_LINK),
        ..Default::default()
    };
    for (start, dir, peers) in [
        (node_ref("x"), Direction::Incoming, vec![local("x")]),
        (node_ref("x"), Direction::Outgoing, vec![local("y")]),
        (
            local("x"),
            Direction::Outgoing,
            vec![local("y"), node_ref("x")],
        ),
        (
            local("y"),
            Direction::Incoming,
            vec![node_ref("x"), local("x")],
        ),
    ] {
        let adj = v.edges(start, dir, &filter).unwrap();
        let actual: Vec<_> = adj
            .into_iter()
            .map(|e| {
                if dir == Direction::Incoming {
                    e.src
                } else {
                    e.dst
                }
            })
            .collect();
        assert_eq!(actual, peers);
    }
    assert_eq!(v.scope(&local("x")), Some(scope("a")));
    assert!(!v.visible(&local("h")).unwrap());
    assert!(!view(&data, &packs, &auth, &working, &[])
        .unwrap()
        .visible(&local("x"))
        .unwrap());
}

#[test]
fn overlay_checks_share_request_budget_and_cover_edges() {
    let data = Data::default();
    let auth = token();
    let working = WorkingSetOverlay::new();
    let mut packs = packs();
    let r = Reg(0);
    for accepted in [true, false] {
        packs.expr_plans.push(ExprPlan {
            ops: vec![
                ExprOp::LoadConst(r, Value::Bool(accepted)),
                ExprOp::Return(r),
            ],
            fields: vec![],
            max_ops: 2,
        });
    }
    packs
        .component_checks
        .insert(TEMP, [("Valid".into(), 0)].into());
    let batches = [batch()];
    let accept = |p: &CompiledPackSet, max_vm_ops| {
        let mut meter = BudgetMeter::new(BudgetLimit {
            max_vm_ops,
            ..Default::default()
        });
        view(&data, p, &auth, &working, &batches)
            .unwrap()
            .charge_overlays(&mut meter)
    };
    // 两个节点各两条指令。若按节点重置预算，第三条就不会被拒绝。
    assert_eq!(
        accept(&packs, 3).unwrap_err().code,
        ErrorCode::BudgetExceeded
    );
    accept(&packs, 4).unwrap();
    packs
        .component_checks
        .insert(TEMP_LINK, [("NoLink".into(), 1)].into());
    let error = accept(&packs, 100).unwrap_err();
    assert_eq!(error.code, ErrorCode::SchemaInvalid);
    assert!(error.message.contains("NoLink"));
}

#[test]
fn overlay_checks_bounds_inside_value_components() {
    let data = Data::default();
    let mut packs = packs();
    let auth = token();
    let working = WorkingSetOverlay::new();
    let label_schema = packs
        .comp_schemas
        .get_mut(&TEMP)
        .unwrap()
        .fields
        .get_mut("label")
        .unwrap();
    label_schema.ty = "record(demo.Price)".into();
    packs.value_types.insert(
        "demo.Price".into(),
        meanwhile_blueprint::ValueSchema {
            checks: BTreeMap::new(),
            fields: [(
                "cents".into(),
                FieldSchema {
                    ty: "int".into(),
                    min: Some(0),
                    max: None,
                    default: None,
                },
            )]
            .into(),
        },
    );
    let check = |cents| {
        let mut b = batch();
        for n in &mut b.nodes {
            let value = fields([("cents", Value::Int(cents))]);
            n.components.insert(TEMP, fields([("label", value)]));
        }
        view(&data, &packs, &auth, &working, &[b]).map(|_| ())
    };
    check(0).unwrap();
    assert_eq!(check(-1).unwrap_err().code, ErrorCode::SchemaInvalid);
}

#[test]
fn malformed_overlays_are_rejected_before_traversal() {
    let data = Data::default();
    let mut packs = packs();
    let auth = token();
    let working = WorkingSetOverlay::new();
    let invalid = |p: &CompiledPackSet, batches: &[EphemeralBatch]| {
        assert_eq!(
            view(&data, p, &auth, &working, batches).err().unwrap().code,
            ErrorCode::SchemaInvalid
        );
    };
    invalid(&packs, &[batch(), batch()]);
    for change in [
        |b: &mut EphemeralBatch| b.nodes.push(b.nodes[0].clone()),
        |b: &mut EphemeralBatch| b.nodes[0] = node("x", META, label("ok")),
        |b: &mut EphemeralBatch| b.nodes[0] = node("x", TEMP_LINK, label("ok")),
        |b: &mut EphemeralBatch| b.nodes[0] = node("x", TEMP, fields([("label", Value::Int(1))])),
        |b: &mut EphemeralBatch| b.edges[0].components.clear(),
        |b: &mut EphemeralBatch| b.edges[0].id = b.anchor_edges[0].edge.id.clone(),
        |b: &mut EphemeralBatch| b.edges[0].dst = NodeId("missing".into()),
        |b: &mut EphemeralBatch| b.anchor_edges[0].src_ref = local("y"),
        |b: &mut EphemeralBatch| b.anchor_edges[0].dst_ref = edge_ref("x"),
    ] {
        let mut b = batch();
        change(&mut b);
        invalid(&packs, &[b]);
    }
    packs
        .comp_schemas
        .get_mut(&TEMP)
        .unwrap()
        .requires
        .push(PRIVATE);
    invalid(&packs, &[batch()]);
    let writes = WorkingSetOverlay {
        components: [(local("x"), Components::new())].into(),
        ..Default::default()
    };
    assert_eq!(
        view(&data, &packs, &auth, &writes, &[]).err().unwrap().code,
        ErrorCode::EphemeralWriteForbidden
    );
}

fn populate(store: &MemoryBackend, partition: &str, weights: &[u8]) {
    use meanwhile_store::OutboxEntry;
    let scope = scope(partition);
    let mut patches = vec![PatchOp::PutNode {
        scope: scope.clone(),
        node: node("root", META, label("ok")),
    }];
    let mut outbox = Vec::new();
    for (i, weight) in weights.iter().enumerate() {
        let name = i.to_string();
        let value = format!("{weight:03}");
        patches.push(PatchOp::PutNode {
            scope: scope.clone(),
            node: node(&name, META, label(&value)),
        });
        patches.push(PatchOp::PutEdge {
            scope: scope.clone(),
            edge: edge(&name, "root", &name, LINK, label("ok")),
        });
        outbox.push(OutboxEntry {
            outbox_seq: 0,
            revision: Revision(0),
            scope: scope.clone(),
            kind: "index_upsert".into(),
            entity: Some(persistent_node(&scope, &NodeId(name))),
            payload: fields([
                ("index", Value::Str("ordered".into())),
                ("key", Value::List(vec![Value::Str(value)])),
            ]),
        });
    }
    let revision = store.open_snapshot("main", None).unwrap().revision();
    store
        .commit(
            "main",
            revision,
            ScopedChangeSet { patches, outbox },
            Receipt {
                request_id: partition.into(),
                request_digest: Hash32([1; 32]),
                revision,
                payload: Value::Null,
            },
        )
        .unwrap();
}

proptest! {
    #[test]
    fn private_partition_cannot_change_order_page_graph_meter_or_version(weights in prop::collection::vec(any::<u8>(), 0..48)) {
        let packs = packs();
        let auth = token();
        let working = WorkingSetOverlay::new();
        let store = MemoryBackend::new(&packs, vec![]);
        populate(&store, "a", &[4, 2, 2, 1]);
        let observe = || {
            let snap = store.open_snapshot("main", None).unwrap();
            let v = view(snap.as_ref(), &packs, &auth, &working, &[]).unwrap();
            let mut budget = BudgetMeter::new(BudgetLimit::default());
            let page = IndexEngine::index_range(
                &v, &v.scopes(), "ordered", &[], Bound::Unbounded, Bound::Unbounded, 2, &mut budget,
            ).unwrap();
            assert_eq!(page.hits.len(), 2);
            let result = neighbors(&v, "root", &mut budget);
            assert_eq!(result.items.len(), 4);
            let usage = (budget.vm_ops, budget.scans, budget.nodes, budget.steps, budget.bytes);
            (page, result, usage, view_version(snap.as_ref(), &auth).unwrap())
        };
        let before = observe();
        populate(&store, "no-read", &weights);
        prop_assert_eq!(observe(), before);
    }
}
