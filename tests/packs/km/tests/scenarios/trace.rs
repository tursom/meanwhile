use super::*;

fn setup() -> World {
    let w = World::new();
    w.seed(vec![
        w.put("evidence", [("km.api.Evidence", m!(locator:"R7"))]),
        build(&w, "K3"),
        build(&w, "M1"),
        w.put("D3", []),
    ]);
    w.run("deploy", vec![activate("D3", "K3", 10, "*")]);
    w
}

// Each page is independently mountable on the same evidence. The continuation
// is an opaque adapter key. Neither it nor the calls enter the durable graph.
fn page(w: &World, id: u32, adopted: bool, flag: bool) -> EphemeralBatch {
    let first = id == 1;
    let attempt = if first { "X1" } else { "X2" };
    let mut b=EphemeralBatch{overlay_id:OverlayId(id),authority_scope:scope(),nodes:vec![
        w.node("page",[("km.check.PageRun",m!(observedAt:11,route:"orders",action:"detail"))]),
        w.node("exchange",[("km.check.Exchange",m!(observedAt:11,mode:"live",method:"GET",target:"test",request:"R7",more:if first{"R7/p2"}else{""}))]),
        w.node(attempt,[("km.check.Invocation",m!(service:"orders",attemptId:attempt,observedAt:if first{12}else{13},outcome:if first{"timeout"}else{"returned"}))])],
        edges:vec![w.edge("send","page","exchange",[("km.check.Sent",m!())])],
        anchor_edges:vec![AnchorEdge{edge:w.edge("sample","evidence","page",[("km.check.Sample",m!())]),src_ref:entity(n("evidence")),dst_ref:local(id,"page")}]
    };
    b.edges.push(if adopted {
        w.edge(
            "try",
            "exchange",
            attempt,
            [("km.check.Attempt", m!()), ("km.check.Adopted", m!())],
        )
    } else {
        w.edge("try", "exchange", attempt, [("km.check.Attempt", m!())])
    });
    if first {
        b.anchor_edges.push(AnchorEdge {
            edge: w.edge("actual", "page", "M1", [("km.check.Loaded", m!())]),
            src_ref: local(id, "page"),
            dst_ref: entity(n("M1")),
        });
    } else {
        b.nodes.push(w.node(
            "pod",
            [(
                "km.release.RuntimeIdentity",
                m!(instanceKey:"pod-3",artifactDigest:"K3",deployment:n("D3")),
            )],
        ));
        b.edges
            .push(w.edge("exec", attempt, "pod", [("km.check.Executed", m!())]));
    }
    if flag {
        b.nodes.push(w.node("flag",[("km.check.FlagEvaluation",m!(key:"amount_in_cents",site:"orders:78",evaluatedAt:13,variant:"false",reason:"fallback"))]));
        b.edges
            .push(w.edge("eval", attempt, "flag", [("km.check.Evaluated", m!())]));
    }
    b
}
fn request(name: &str) -> QueryRequest {
    query(name, args!(evidence:n("evidence")))
}
fn pending(out: QueryOutcome, locator: &str) -> ContinuationToken {
    let QueryOutcome::NeedsOverlay {
        continuation,
        requests,
    } = out
    else {
        panic!("unexpected {out:?}")
    };
    assert_eq!(requests.len(), 1);
    assert_eq!(requests[0].authority_scope, scope());
    assert_eq!(requests[0].evidence_ref, locator);
    continuation
}
fn loaded(locator: &str, batch: EphemeralBatch) -> ResumePayload {
    ResumePayload::Overlays {
        chunks: vec![OverlayChunk::Loaded {
            evidence_ref: locator.into(),
            batch,
        }],
    }
}
fn missing(locator: &str) -> ResumePayload {
    ResumePayload::Overlays {
        chunks: vec![OverlayChunk::Unavailable {
            evidence_ref: locator.into(),
            reason: "expired".into(),
        }],
    }
}
fn second(w: &World, name: &str) -> ContinuationToken {
    let c = pending(w.ask(request(name)).unwrap(), "R7");
    pending(w.resume(c, loaded("R7", page(w, 1, false, false))), "R7/p2")
}

#[test]
fn s45_bounded_r7_continuation_is_snapshot_bound_and_read_only() {
    let w = setup();
    let before = w.rev();
    let c = second(&w, "km.check.Attempts");
    let QueryOutcome::Done {
        data: List(partial),
        complete: false,
        ..
    } = w.resume(c, missing("R7/p2"))
    else {
        panic!()
    };
    assert_eq!(col(&partial, "attempt"), ["X1".val()]);
    let QueryOutcome::Done {
        data: List(partial),
        complete: false,
        ..
    } = w.resume(second(&w, "km.check.Adopted"), missing("R7/p2"))
    else {
        panic!()
    };
    assert!(partial.is_empty());
    assert_eq!(w.rev(), before);
    let c = second(&w, "km.check.Attempts");
    w.reserve(&["new-head"]);
    let done = w.resume(c.clone(), loaded("R7/p2", page(&w, 2, true, true)));
    assert!(matches!(done,QueryOutcome::Done{revision,..} if revision==before));
    let hits = rows(done);
    assert_eq!(col(&hits, "attempt"), ["X1".val(), "X2".val()]);
    assert_eq!(col(&hits, "outcome"), ["timeout".val(), "returned".val()]);
    assert_eq!(
        w.rt.resume_query(
            &w.store,
            &w.plan,
            ResumeRequest {
                token: reader(),
                continuation: c,
                payload: missing("R7/p2")
            }
        )
        .unwrap_err()
        .code,
        ErrorCode::InvalidContinuation
    );
    for name in ["X1", "X2", "exchange", "flag", "page"] {
        assert!(w
            .snapshot()
            .read_node(&scope(), &NodeId(name.into()))
            .unwrap()
            .is_none());
    }
    // A new query has no mounted arena. The same IDs are reusable.
    let mut limited = request("km.check.Attempts");
    limited.budget.max_nodes = 1;
    let c = pending(w.ask(limited).unwrap(), "R7");
    assert_eq!(
        w.rt.resume_query(
            &w.store,
            &w.plan,
            ResumeRequest {
                token: reader(),
                continuation: c,
                payload: loaded("R7", page(&w, 1, false, false))
            }
        )
        .unwrap_err()
        .code,
        ErrorCode::BudgetExceeded
    );
    let mut patch = w.batch(
        "illegal",
        vec![call(
            "km.api.Publish",
            args!(item:Ref(local(1,"X1")),days:7),
        )],
    );
    patch.batch.overlays.push(page(&w, 1, false, false));
    assert_eq!(
        w.apply(patch).unwrap_err().code,
        ErrorCode::EphemeralWriteForbidden
    );
}

#[test]
fn p06_p10_only_adopted_execution_supplies_origin_and_flag() {
    let w = setup();
    let trace = |name, adopt, flag| {
        rows(w.resume(second(&w, name), loaded("R7/p2", page(&w, 2, adopt, flag))))
    };
    assert_eq!(
        trace("km.check.Adopted", true, true),
        [m!(service:"orders",attempt:"X2")]
    );
    assert!(trace("km.check.ResponseSource", false, true).is_empty());
    assert_eq!(
        trace("km.check.ResponseSource", true, false),
        [m!(instance:"pod-3",deployment:n("D3"),verified:true)]
    );
    assert_eq!(
        trace("km.check.Flags", true, true),
        [m!(key:"amount_in_cents",site:"orders:78",variant:"false",reason:"fallback",at:13)]
    );
    assert!(trace("km.check.Flags", true, false).is_empty());
    let mut q = request("km.check.ActualLoad");
    q.overlays.push(page(&w, 1, false, false));
    assert_eq!(rows(w.ask(q).unwrap()), [n("M1")]);
    let mut unrelated = page(&w, 2, true, true);
    unrelated.nodes[1].components.insert(
        w.plan.comp_by_name["km.check.Exchange"],
        m!(observedAt:11,mode:"live",method:"GET",target:"test",request:"R8",more:""),
    );
    assert!(rows(w.resume(second(&w, "km.check.Adopted"), loaded("R7/p2", unrelated))).is_empty());
}

#[test]
fn s46_history_and_old_locator_cannot_restore_access() {
    let w = setup();
    let at = w.rev();
    let c = second(&w, "km.check.Attempts");
    let mut revoked = reader();
    revoked.scope_grants.clear();
    revoked.auth_epoch += 1;
    let resume = ResumeRequest {
        token: revoked.clone(),
        continuation: c,
        payload: loaded("R7/p2", page(&w, 2, true, true)),
    };
    assert_eq!(
        w.rt.resume_query(&w.store, &w.plan, resume)
            .unwrap_err()
            .code,
        ErrorCode::AuthEpochExpired
    );
    let denied = |id| {
        let mut q = query("km.check.Attempts", args!(evidence:n(id)));
        q.token = revoked.clone();
        q.at = Some(at);
        w.ask(q).unwrap_err()
    };
    assert_eq!(denied("evidence"), denied("invented"));
    assert_eq!(denied("evidence").code, ErrorCode::NotFound);
}
