use super::*;
use crate::{AnchorEdge, ContinuationToken, OverlayChunk, ResumeRequest};
use meanwhile_blueprint::AnalyzerKind::{CjkNgram, FuzzyTrigram, TokenBm25};
use meanwhile_blueprint::{
    CompiledCompSchema, CompiledIndexSpec, CompiledSearchSpec, ExprOp, ExprPlan, GraphOpSpec, Reg,
    SlotRef, TargetKind,
};
use meanwhile_compiler::PlanCache;
use meanwhile_compute::OperatorRegistry;
use meanwhile_index::SearchHit;
use meanwhile_model::*;
use meanwhile_store::{MemoryBackend, OutboxEntry, PatchOp, Receipt, ScopedChangeSet, WorldStore};
use std::sync::Arc;

mod retry;

const DATA: CompTypeId = CompTypeId(1);
const LINK: CompTypeId = CompTypeId(2);

fn scope() -> ScopeId {
    ScopeId("s".into())
}
fn entity(id: &str) -> EntityRef {
    EntityRef::Persistent {
        scope: scope(),
        id: EntityId::Node(NodeId(id.into())),
    }
}
fn str_value(value: &str) -> Value {
    Value::Str(value.into())
}
fn expression(ops: Vec<ExprOp>) -> ExprPlan {
    ExprPlan {
        max_ops: ops.len() as u32,
        ops,
        fields: vec!["k".into()],
    }
}
fn overlay(id: u32, source: &str) -> EphemeralBatch {
    EphemeralBatch {
        authority_scope: scope(),
        overlay_id: OverlayId(id),
        edges: vec![],
        nodes: vec![Node {
            id: NodeId("local".into()),
            generation: Generation(1),
            components: BTreeMap::new(),
        }],
        anchor_edges: vec![AnchorEdge {
            edge: Edge {
                id: EdgeId("link".into()),
                src: NodeId(source.into()),
                dst: NodeId("local".into()),
                generation: Generation(1),
                components: BTreeMap::from([(LINK, Value::Map(BTreeMap::new()))]),
            },
            src_ref: entity(source),
            dst_ref: EntityRef::Ephemeral {
                overlay: OverlayId(id),
                id: EntityId::Node(NodeId("local".into())),
            },
        }],
    }
}

struct Fixture {
    engine: RuntimeEngine,
    packs: CompiledPackSet,
    store: MemoryBackend,
    req: QueryRequest,
}

impl Fixture {
    fn new(body: Vec<Statement>) -> Self {
        use ExprOp::*;
        let mut packs = CompiledPackSet::default();
        packs.queries.insert(
            "p.q".into(),
            QueryPlan {
                guide: None,
                params: BTreeMap::new(),
                body,
            },
        );
        packs.comp_by_name.insert("p.Link".into(), LINK);
        packs.comp_schemas.insert(
            LINK,
            CompiledCompSchema {
                target: TargetKind::Edge,
                ephemeral: true,
                edge_index: true,
                role: Default::default(),
                fields: BTreeMap::new(),
                requires: vec![],
            },
        );
        packs.indexes.insert(
            "p.i".into(),
            CompiledIndexSpec {
                target_component: DATA,
                filter_expr: None,
                order_by: vec!["k".into()],
            },
        );
        packs.search_indexes.insert(
            "p.t".into(),
            CompiledSearchSpec {
                target_component: DATA,
                fields: vec!["k".into()],
                analyzers: vec![CjkNgram, TokenBm25, FuzzyTrigram],
                scope_partitioned: true,
            },
        );
        packs.expr_plans = vec![
            expression(vec![LoadConst(Reg(0), str_value("alpha")), Return(Reg(0))]),
            expression(vec![
                LoadSlot(Reg(0), SlotRef::CurrentNode),
                GetField(Reg(1), Reg(0), DATA, 0),
                Return(Reg(1)),
            ]),
            expression(vec![LoadSlot(Reg(0), SlotRef::Param(0)), Return(Reg(0))]),
            expression(vec![LoadSlot(Reg(0), SlotRef::Accumulator), Return(Reg(0))]),
        ];
        packs.graph_specs.push(GraphOpSpec::Traverse {
            direction: Direction::Outgoing,
            edge_filter: Default::default(),
            edge_guard: None,
            node_filter: None,
            overlay_ref_comp: Some((DATA, "k".into())),
            max_depth: 1,
            budget: Default::default(),
        });
        let store = MemoryBackend::new(&packs, vec![]);
        let mut changes = ScopedChangeSet {
            patches: vec![],
            outbox: vec![],
        };
        for (id, key) in [("a", "alpha"), ("b", "alpha"), ("c", "beta"), ("d", "")] {
            let mut components = BTreeMap::new();
            if !key.is_empty() {
                components.insert(
                    DATA,
                    Value::Map(BTreeMap::from([("k".into(), str_value(key))])),
                );
                for (index, field, value) in [
                    ("p.t", "document", str_value(key)),
                    ("p.i", "key", Value::List(vec![str_value(key)])),
                ] {
                    changes.outbox.push(OutboxEntry {
                        outbox_seq: 0,
                        revision: Revision(0),
                        scope: scope(),
                        kind: "index_upsert".into(),
                        entity: Some(entity(id)),
                        payload: Value::Map(BTreeMap::from([
                            ("index".into(), str_value(index)),
                            (field.into(), value),
                        ])),
                    });
                }
            }
            changes.patches.push(PatchOp::PutNode {
                scope: scope(),
                node: Node {
                    id: NodeId(id.into()),
                    generation: Generation(1),
                    components,
                },
            });
        }
        store
            .commit(
                "main",
                Revision(0),
                changes,
                Receipt {
                    request_id: "setup".into(),
                    request_digest: Hash32([0; 32]),
                    revision: Revision(0),
                    payload: Value::Null,
                },
            )
            .unwrap();
        let grant = ScopeGrant {
            perms: BTreeSet::from([ActionPerm::Read]),
            ..Default::default()
        };
        let token = AuthorityToken {
            principal: "reader".into(),
            auth_epoch: 1,
            purpose: Purpose::UserQuery,
            scope_grants: BTreeMap::from([(scope(), grant)]),
        };
        let req = QueryRequest {
            token,
            query: "p.q".into(),
            branch: "main".into(),
            at: None,
            params: BTreeMap::new(),
            overlays: vec![],
            budget: Default::default(),
        };
        Self {
            engine: RuntimeEngine::new(
                Arc::new(PlanCache::new(1)),
                OperatorRegistry::with_builtins(),
            ),
            store,
            packs,
            req,
        }
    }

    fn start(&self) -> QueryOutcome {
        self.engine
            .query(&self.store, &self.packs, self.req.clone())
            .unwrap()
    }

    fn resume(
        &self,
        continuation: ContinuationToken,
        payload: ResumePayload,
    ) -> Result<QueryOutcome, KernelError> {
        self.engine.resume_query(
            &self.store,
            &self.packs,
            ResumeRequest {
                continuation,
                payload,
                token: self.req.token.clone(),
            },
        )
    }
}

fn range(limit: u32) -> Statement {
    QueryStmt::IndexRange {
        index: "p.i".into(),
        prefix: vec![],
        gt: None,
        lte: None,
        limit,
    }
}
fn expand() -> Statement {
    QueryStmt::ExpandOverlay {
        evidence_ref: 1,
        required_comps: vec!["p.Link".into()],
    }
}
fn semantic() -> Statement {
    QueryStmt::SemanticSearch {
        index: "p.t".into(),
        query: 0,
        limit: 2,
    }
}
fn done(outcome: QueryOutcome, expected_complete: bool) -> Vec<Value> {
    let QueryOutcome::Done {
        data: Value::List(items),
        complete,
        ..
    } = outcome
    else {
        panic!("{outcome:?}")
    };
    assert_eq!(complete, expected_complete);
    items
}

#[test]
fn explicit_expansion_deduplicates_and_remembers_unavailable() {
    let mut f = Fixture::new(vec![range(3), expand(), expand()]);
    f.req.budget.max_scans = 3;
    let QueryOutcome::NeedsOverlay {
        requests,
        continuation,
    } = f.start()
    else {
        panic!()
    };
    assert_eq!(
        requests
            .iter()
            .map(|r| &*r.evidence_ref)
            .collect::<Vec<_>>(),
        ["alpha", "beta"]
    );
    let result = f
        .resume(
            continuation,
            ResumePayload::Overlays {
                chunks: vec![
                    OverlayChunk::Unavailable {
                        evidence_ref: "beta".into(),
                        reason: "absent".into(),
                    },
                    OverlayChunk::Loaded {
                        evidence_ref: "alpha".into(),
                        batch: overlay(1, "a"),
                    },
                ],
            },
        )
        .unwrap();
    assert_eq!(done(result, false).len(), 3);
}

#[test]
fn collection_requires_complete_overlay_replies_across_resume() {
    use ExprOp::*;
    let mut f = Fixture::new(vec![
        range(3),
        expand(),
        QueryStmt::Project {
            filter_expr: None,
            fields: [("count".into(), 4)].into(),
        },
    ]);
    let r = Reg(0);
    f.packs.expr_plans.push(expression(vec![
        LoadSlot(r, SlotRef::CurrentNode),
        Collect {
            dst: r,
            source: Some((r, Direction::Outgoing)),
            component: LINK,
            reducer: meanwhile_blueprint::AggregateKind::Count,
            initial: Value::Int(0),
            project: 4,
            resume: 4,
        },
        LoadConst(r, Value::Bool(true)),
        Return(r),
        Return(r),
    ]));
    let run = |second| {
        let QueryOutcome::NeedsOverlay { continuation, .. } = f.start() else {
            panic!()
        };
        f.resume(
            continuation,
            ResumePayload::Overlays {
                chunks: vec![
                    OverlayChunk::Loaded {
                        evidence_ref: "alpha".into(),
                        batch: overlay(1, "a"),
                    },
                    second,
                ],
            },
        )
    };
    let err = run(OverlayChunk::Unavailable {
        evidence_ref: "beta".into(),
        reason: "missing".into(),
    })
    .unwrap_err();
    assert_eq!(err.code, ErrorCode::GuardRejected);
    let result = run(OverlayChunk::Loaded {
        evidence_ref: "beta".into(),
        batch: overlay(2, "c"),
    })
    .unwrap();
    assert_eq!(
        done(result, true),
        [1, 0, 1].map(|n| Value::Map([("count".into(), Value::Int(n))].into()))
    );
}

#[test]
fn reject_missing_extra_repeated_wrong_scope_and_reused_overlay_ids() {
    let f = Fixture::new(vec![range(3), expand()]);
    let loaded = |key: &str, batch| OverlayChunk::Loaded {
        evidence_ref: key.into(),
        batch,
    };
    let a = loaded("alpha", overlay(1, "a"));
    let b = loaded("beta", overlay(2, "c"));
    let mut wrong = overlay(1, "a");
    wrong.authority_scope = ScopeId("other".into());
    for chunks in [
        vec![a.clone()],
        vec![a.clone(), b.clone(), b.clone()],
        vec![a.clone(), loaded("alpha", overlay(2, "b"))],
        vec![loaded("alpha", wrong), b.clone()],
        vec![a.clone(), loaded("beta", overlay(1, "c"))],
        vec![a, loaded("unknown", overlay(2, "c"))],
    ] {
        let QueryOutcome::NeedsOverlay { continuation, .. } = f.start() else {
            panic!()
        };
        let err = f
            .resume(continuation, ResumePayload::Overlays { chunks })
            .unwrap_err();
        assert_eq!(err.code, ErrorCode::InvalidContinuation);
    }
}

#[test]
fn traversal_replays_only_after_loading_and_matches_premounted_result() {
    let mut f = Fixture::new(vec![
        QueryStmt::IndexMin {
            index: "p.i".into(),
            prefix: vec![],
            gt: Some(0),
            lte: None,
        },
        QueryStmt::GraphOp {
            seed: None,
            graph: 0,
        },
    ]);
    let QueryOutcome::NeedsOverlay {
        continuation,
        requests,
    } = f.start()
    else {
        panic!()
    };
    assert_eq!(requests[0].evidence_ref, "beta");
    let batch = overlay(9, "c");
    let expected = vec![
        Value::Ref(entity("c")),
        Value::Ref(batch.anchor_edges[0].dst_ref.clone()),
    ];
    let result = f
        .resume(
            continuation,
            ResumePayload::Overlays {
                chunks: vec![OverlayChunk::Loaded {
                    evidence_ref: "beta".into(),
                    batch: batch.clone(),
                }],
            },
        )
        .unwrap();
    assert_eq!(done(result, true), expected);
    assert!(matches!(f.start(), QueryOutcome::NeedsOverlay { .. }));
    f.req.overlays.push(batch);
    assert_eq!(done(f.start(), true), expected);
}

fn hit(id: &str, score_micros: i64) -> SearchHit {
    SearchHit {
        entity: entity(id),
        score_micros,
    }
}
fn search(rev: u64, hits: Vec<SearchHit>) -> SearchChunk {
    SearchChunk::Loaded {
        search_index: "p.t".into(),
        indexed_rev: Revision(rev),
        hits,
    }
}
fn text() -> Statement {
    QueryStmt::TextSearch {
        index: "p.t".into(),
        query: 0,
        limit: 2,
    }
}

#[test]
fn semantic_candidates_filtered_before_budget_and_limit_then_deduplicated() {
    let mut f = Fixture::new(vec![
        semantic(),
        QueryStmt::Project {
            filter_expr: None,
            fields: BTreeMap::from([("score".into(), 3)]),
        },
    ]);
    let mut grant = f.req.token.scope_grants[&scope()].clone();
    grant
        .redacted_fields
        .insert(DATA, BTreeSet::from(["k".into()]));
    f.req
        .token
        .scope_grants
        .insert(ScopeId("other".into()), grant);
    f.req.budget.max_scans = 2;
    let QueryOutcome::NeedsSearch {
        requests,
        continuation,
    } = f.start()
    else {
        panic!()
    };
    assert_eq!(requests[0].authorized_scopes, [scope()]);
    let outside = SearchHit {
        entity: EntityRef::Persistent {
            scope: ScopeId("other".into()),
            id: EntityId::Node(NodeId("a".into())),
        },
        score_micros: i64::MAX,
    };
    let hits = vec![
        outside,
        hit("gone", 99),
        hit("d", 98),
        hit("a", -3),
        hit("a", 5),
        hit("c", 6),
    ];
    let result = f
        .resume(
            continuation,
            ResumePayload::Search {
                chunks: vec![search(1, hits)],
            },
        )
        .unwrap();
    let scores = [6, 5].map(|n| Value::Map(BTreeMap::from([("score".into(), Value::Int(n))])));
    assert_eq!(done(result, true), scores);
}

#[test]
fn lexical_and_semantic_seeds_are_grounded_once_per_entity() {
    let mut f = Fixture::new(vec![
        text(),
        semantic(),
        QueryStmt::GraphOp {
            seed: None,
            graph: 1,
        },
    ]);
    f.packs.graph_specs.push(GraphOpSpec::Neighbors {
        direction: Direction::Outgoing,
        edge_filter: Default::default(),
        edge_guard: None,
        node_filter: None,
        limit: 10,
    });
    f.req.overlays = vec![overlay(1, "a"), overlay(2, "c")];
    let QueryOutcome::NeedsSearch { continuation, .. } = f.start() else {
        panic!()
    };
    let result = f
        .resume(
            continuation,
            ResumePayload::Search {
                chunks: vec![search(1, vec![hit("a", 2), hit("c", 3)])],
            },
        )
        .unwrap();
    let expected: Vec<_> = f
        .req
        .overlays
        .iter()
        .map(|b| Value::Ref(b.anchor_edges[0].dst_ref.clone()))
        .collect();
    assert_eq!(done(result, true), expected);
}

#[test]
fn lexical_needs_one_scan_per_visible_document_even_for_non_matches() {
    let mut f = Fixture::new(vec![text()]);
    // Both matches precede the non-match. An incomplete corpus cannot be ranked.
    f.req.budget.max_scans = 2;
    assert!(done(f.start(), false).is_empty());
    f.req.budget.max_scans = 3;
    assert_eq!(done(f.start(), true).len(), 2);

    f.req.budget.max_scans = 0;
    f.req
        .token
        .scope_grants
        .get_mut(&scope())
        .unwrap()
        .redacted_fields
        .insert(DATA, BTreeSet::from(["k".into()]));
    assert!(done(f.start(), true).is_empty());
}

#[test]
fn lexical_and_fallback_use_only_the_enabled_analyzers() {
    let token_only = |stmt| {
        let mut f = Fixture::new(vec![stmt]);
        f.packs.search_indexes.get_mut("p.t").unwrap().analyzers = vec![TokenBm25];
        f.packs.expr_plans[0].ops[0] = ExprOp::LoadConst(Reg(0), str_value("alphax"));
        f
    };
    let direct = token_only(text());
    assert!(done(direct.start(), true).is_empty());

    let fallback = token_only(semantic());
    let QueryOutcome::NeedsSearch { continuation, .. } = fallback.start() else {
        panic!()
    };
    let result = fallback
        .resume(
            continuation,
            ResumePayload::Search {
                chunks: vec![search(0, vec![])],
            },
        )
        .unwrap();
    assert!(done(result, false).is_empty());
}

#[test]
fn both_failure_modes_use_snapshot_documents_and_mark_incomplete() {
    let expected = done(Fixture::new(vec![text()]).start(), true);
    assert_eq!(expected.len(), 2);
    for chunk in [
        search(0, vec![]),
        SearchChunk::Unavailable {
            search_index: "p.t".into(),
            reason: "offline".into(),
        },
    ] {
        let f = Fixture::new(vec![semantic()]);
        let QueryOutcome::NeedsSearch { continuation, .. } = f.start() else {
            panic!()
        };
        let result = f
            .resume(
                continuation,
                ResumePayload::Search {
                    chunks: vec![chunk],
                },
            )
            .unwrap();
        assert!(
            matches!(&result, QueryOutcome::Done { degraded: Some(reason), .. } if reason == "semantic_index_lag")
        );
        assert_eq!(done(result, false), expected);
    }
}

#[test]
fn rejects_wrong_kind_cardinality_index_and_future_revision() {
    let f = Fixture::new(vec![semantic()]);
    for payload in [
        ResumePayload::Overlays { chunks: vec![] },
        ResumePayload::Search { chunks: vec![] },
        ResumePayload::Search {
            chunks: vec![search(1, vec![]); 2],
        },
        ResumePayload::Search {
            chunks: vec![search(2, vec![])],
        },
        ResumePayload::Search {
            chunks: vec![SearchChunk::Unavailable {
                search_index: "other".into(),
                reason: String::new(),
            }],
        },
    ] {
        let QueryOutcome::NeedsSearch { continuation, .. } = f.start() else {
            panic!()
        };
        assert_eq!(
            f.resume(continuation, payload).unwrap_err().code,
            ErrorCode::InvalidContinuation
        );
    }
}

#[test]
fn empty_rows_never_create_a_parameter_projection_or_overlay_request() {
    let project = QueryStmt::Project {
        filter_expr: None,
        fields: BTreeMap::from([("value".into(), 2)]),
    };
    let mut f = Fixture::new(vec![range(3), expand(), project.clone()]);
    f.req.token.scope_grants.clear();
    assert!(done(f.start(), true).is_empty());
    f.packs.views.insert(
        "p.v".into(),
        QueryPlan {
            guide: None,
            params: BTreeMap::from([("x".into(), "int".into())]),
            body: vec![project],
        },
    );
    f.req.query = "p.v".into();
    f.req.params.insert("x".into(), Value::Int(42));
    assert_eq!(
        done(f.start(), true),
        [Value::Map(BTreeMap::from([(
            "value".into(),
            Value::Int(42)
        )]))]
    );
}

#[test]
fn limits_and_meter_survive_suspension() {
    let f = Fixture::new(vec![range(1)]);
    assert_eq!(done(f.start(), false), [Value::Ref(entity("a"))]);
    let mut f = Fixture::new(vec![range(3), semantic()]);
    f.req.budget.max_scans = 3;
    let QueryOutcome::NeedsSearch { continuation, .. } = f.start() else {
        panic!()
    };
    let result = f
        .resume(
            continuation,
            ResumePayload::Search {
                chunks: vec![search(1, vec![hit("a", 1)])],
            },
        )
        .unwrap();
    assert!(done(result, false).is_empty());
}

#[test]
fn preloaded_shared_locator_suppresses_only_its_own_request() {
    let mut f = Fixture::new(vec![range(3), expand()]);
    f.req.overlays = vec![overlay(1, "b")];
    f.req.budget.max_nodes = 2;
    let QueryOutcome::NeedsOverlay {
        continuation,
        requests,
    } = f.start()
    else {
        panic!()
    };
    assert_eq!(requests.len(), 1);
    assert_eq!(requests[0].evidence_ref, "beta");
    let result = f
        .resume(
            continuation,
            ResumePayload::Overlays {
                chunks: vec![OverlayChunk::Loaded {
                    evidence_ref: "beta".into(),
                    batch: overlay(2, "c"),
                }],
            },
        )
        .unwrap();
    assert_eq!(done(result, true).len(), 3);
}

#[test]
fn score_ties_and_partial_search_are_independent_of_input_order() {
    let mut f = Fixture::new(vec![semantic()]);
    f.req.budget.max_scans = 1;
    let mut hits = vec![hit("b", 7), hit("c", 1), hit("a", 7), hit("a", 2)];
    for _ in 0..2 {
        let QueryOutcome::NeedsSearch { continuation, .. } = f.start() else {
            panic!()
        };
        let result = f
            .resume(
                continuation,
                ResumePayload::Search {
                    chunks: vec![search(1, hits.clone())],
                },
            )
            .unwrap();
        assert_eq!(
            done(result, false),
            [Value::Map(BTreeMap::from([
                ("entity".into(), Value::Ref(entity("a"))),
                ("score".into(), Value::Int(7))
            ]))]
        );
        hits.reverse();
    }
}

#[test]
fn successive_search_and_overlay_waits_preserve_degradation_and_vm_meter() {
    let mut f = Fixture::new(vec![text(), semantic(), expand()]);
    // Two constant expressions and two field reads, with no evaluation replay.
    f.req.budget.max_vm_ops = 10;
    let QueryOutcome::NeedsSearch { continuation, .. } = f.start() else {
        panic!()
    };
    let response = f
        .resume(
            continuation,
            ResumePayload::Search {
                chunks: vec![search(0, vec![])],
            },
        )
        .unwrap();
    let QueryOutcome::NeedsOverlay {
        requests,
        continuation,
    } = response
    else {
        panic!()
    };
    assert_eq!(requests.len(), 1);
    assert_eq!(requests[0].evidence_ref, "alpha");
    let result = f
        .resume(
            continuation,
            ResumePayload::Overlays {
                chunks: vec![OverlayChunk::Unavailable {
                    evidence_ref: "alpha".into(),
                    reason: String::new(),
                }],
            },
        )
        .unwrap();
    assert!(
        matches!(&result, QueryOutcome::Done { degraded: Some(reason), .. } if reason == "semantic_index_lag")
    );
    assert_eq!(done(result, false).len(), 2);
}

#[test]
fn output_budget_keeps_only_whole_rows() {
    let row = Value::Ref(entity("a"));
    let mut f = Fixture::new(vec![range(3)]);
    f.req.budget.max_bytes = row.canonical_bytes().len();
    assert_eq!(done(f.start(), false), [row]);
    let project = QueryStmt::Project {
        filter_expr: None,
        fields: BTreeMap::from([("x".into(), 1)]),
    };
    let mut f = Fixture::new(vec![range(3), project]);
    let row = Value::Map(BTreeMap::from([("x".into(), str_value("alpha"))]));
    f.req.budget.max_bytes = row.canonical_bytes().len();
    assert_eq!(done(f.start(), false), [row]);
}
