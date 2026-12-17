use super::*;
use meanwhile_index::SearchHit;

fn attempts(c: &Case) -> EphemeralBatch {
    let overlay_id = OverlayId(5);
    let mut batch = EphemeralBatch {
        overlay_id,
        authority_scope: scope(),
        nodes: vec![],
        edges: vec![],
        anchor_edges: vec![],
    };
    for (instance, adopted) in [("C1", false), ("C3", true)] {
        let id = NodeId(instance.into());
        let data = map([
            ("instance", text(instance)),
            ("adopted", Bool(adopted)),
            ("cents", Bool(false)),
        ]);
        batch.nodes.push(Node {
            id: id.clone(),
            generation: Generation(1),
            components: BTreeMap::from([(c.id("km.api.Invocation"), data)]),
        });
        batch.anchor_edges.push(AnchorEdge {
            edge: Edge {
                id: EdgeId(format!("attempt-{instance}")),
                src: id.clone(),
                dst: NodeId("request".into()),
                generation: Generation(1),
                components: BTreeMap::from([(c.id("km.api.Attempt"), map([]))]),
            },
            src_ref: EntityRef::Ephemeral {
                overlay: overlay_id,
                id: EntityId::Node(id),
            },
            dst_ref: node_ref("request"),
        });
    }
    batch
}
fn trace() -> QueryRequest {
    query("km.api.Trace", [("request", node("request"))])
}
fn evidence() -> Case {
    let c = Case::new(&KM);
    c.seed(vec![c.put(
        "request",
        [("km.api.Evidence", map([("locator", text("R7"))]))],
    )]);
    c
}
#[test]
fn r7_anchors_reverse_lookup_both_attempts_and_arena_release() {
    let c = evidence();
    let QueryOutcome::NeedsOverlay {
        continuation,
        requests,
    } = c.query(trace())
    else {
        panic!()
    };
    assert_eq!(requests.len(), 1);
    assert_eq!(requests[0].evidence_ref, "R7");
    assert_eq!(requests[0].authority_scope, scope());
    let loaded = ResumePayload::Overlays {
        chunks: vec![OverlayChunk::Loaded {
            evidence_ref: "R7".into(),
            batch: attempts(&c),
        }],
    };
    let QueryOutcome::Done {
        data,
        complete: true,
        ..
    } = c.answer(continuation.clone(), loaded.clone()).unwrap()
    else {
        panic!()
    };
    assert_eq!(
        c.answer(continuation, loaded).unwrap_err().code,
        ErrorCode::InvalidContinuation
    );
    let row = |instance, adopted| {
        map([
            ("instance", text(instance)),
            ("adopted", Bool(adopted)),
            ("cents", Bool(false)),
        ])
    };
    assert_eq!(data, List(vec![row("C1", false), row("C3", true)]));
    let mut mounted = trace();
    mounted.overlays.push(attempts(&c));
    assert_eq!(c.data(mounted), data);
    assert!(c
        .snapshot()
        .read_node(&scope(), &NodeId("C3".into()))
        .unwrap()
        .is_none());
    let QueryOutcome::NeedsOverlay { continuation, .. } = c.query(trace()) else {
        panic!("overlay escaped its request")
    };
    let missing = ResumePayload::Overlays {
        chunks: vec![OverlayChunk::Unavailable {
            evidence_ref: "R7".into(),
            reason: "expired".into(),
        }],
    };
    assert!(
        matches!(c.answer(continuation,missing).unwrap(),QueryOutcome::Done{complete:false,data:List(v),..} if v.is_empty())
    );
}
#[test]
fn loaded_but_missing_required_evidence_is_incomplete() {
    let c = evidence();
    let QueryOutcome::NeedsOverlay { continuation, .. } = c.query(trace()) else {
        panic!()
    };
    let mut batch = attempts(&c);
    batch.anchor_edges.clear();
    let payload = ResumePayload::Overlays {
        chunks: vec![OverlayChunk::Loaded {
            evidence_ref: "R7".into(),
            batch,
        }],
    };
    assert!(
        matches!(c.answer(continuation,payload).unwrap(),QueryOutcome::Done{complete:false,data:List(items),..} if items.is_empty())
    );
}
#[test]
fn revoked_epoch_and_ephemeral_write_are_rejected() {
    let c = evidence();
    let QueryOutcome::NeedsOverlay { continuation, .. } = c.query(trace()) else {
        panic!()
    };
    let req = ResumeRequest {
        token: AuthorityToken {
            auth_epoch: 4,
            ..token()
        },
        continuation,
        payload: ResumePayload::Overlays { chunks: vec![] },
    };
    assert_eq!(
        c.rt.resume_query(&c.store, &c.packs, req).unwrap_err().code,
        ErrorCode::AuthEpochExpired
    );
    let item = Ref(EntityRef::Ephemeral {
        overlay: OverlayId(5),
        id: EntityId::Node(NodeId("C3".into())),
    });
    let mut req = c.batch(
        "ephemeral",
        vec![call("km.api.Publish", [("item", item), ("days", Int(1))])],
    );
    req.batch.overlays.push(attempts(&c));
    assert_eq!(
        c.rt.apply(&c.store, &c.packs, req).unwrap_err().code,
        ErrorCode::EphemeralWriteForbidden
    );
    assert_eq!(c.snapshot().revision(), Revision(1));
}
#[test]
fn s08_search_lag_falls_back_to_text_and_checks_current_graph() {
    let c = km::decisions();
    for (created, mode) in [(11, 0), (11, 1), (11, 2), (5, 0)] {
        let q = query(
            "km.api.Grounded",
            [("created", Int(created)), ("text", text("老单 变了"))],
        );
        let QueryOutcome::NeedsSearch {
            continuation,
            requests,
        } = c.query(q)
        else {
            panic!()
        };
        assert_eq!(requests[0].authorized_scopes, vec![scope()]);
        let search_index = requests[0].search_index.clone();
        let chunk = match mode {
            0 => SearchChunk::Unavailable {
                search_index,
                reason: "offline".into(),
            },
            1 => SearchChunk::Loaded {
                search_index,
                indexed_rev: Revision(1),
                hits: vec![],
            },
            _ => SearchChunk::Loaded {
                search_index,
                indexed_rev: requests[0].snapshot_rev,
                hits: [
                    node_ref("note"),
                    node_ref("missing"),
                    node_ref("before"),
                    EntityRef::Persistent {
                        scope: ScopeId("hidden".into()),
                        id: EntityId::Node(NodeId("note".into())),
                    },
                ]
                .into_iter()
                .map(|entity| SearchHit {
                    entity,
                    score_micros: 999,
                })
                .collect(),
            },
        };
        let QueryOutcome::Done {
            data,
            complete,
            degraded,
            ..
        } = c
            .answer(
                continuation,
                ResumePayload::Search {
                    chunks: vec![chunk],
                },
            )
            .unwrap()
        else {
            panic!()
        };
        assert_eq!(complete, mode == 2);
        assert_eq!(
            degraded.as_deref(),
            (mode != 2).then_some("semantic_index_lag")
        );
        assert_eq!(
            data,
            if created >= 10 {
                List(vec![map([
                    ("basis", text("created")),
                    ("source", text("after")),
                ])])
            } else {
                List(vec![])
            }
        );
    }
}
