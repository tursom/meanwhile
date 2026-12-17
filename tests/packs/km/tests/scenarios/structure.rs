use super::*;

fn oid(id: &str) -> Value {
    Str(format!("{id:0>40}"))
}
fn commit(id: &str, tree: &str, parents: &[&str]) -> CommandCall {
    call(
        "km.git.ImportCommit",
        args!(item:n(id),repository:"orders",algorithm:"sha1",oid:oid(id),tree:tree,message:"msg",parents:List(parents.iter().map(|p|oid(p)).collect())),
    )
}
fn parent(w: &World, child: &str, p: &str, position: i64) -> CommandCall {
    let id = format!("{child}-{position}");
    w.seed(vec![w.link(
        &id,
        child,
        p,
        [("km.git.ParentSlot", m!(position:position,oid:oid(p)))],
    )]);
    call(
        "km.git.ResolveParent",
        args!(link:e(&id),child:n(child),parent:n(p),position:position),
    )
}

#[test]
fn p01_git_alone_ordered_parents_shared_objects_and_shallow_boundary() {
    let w = World::with(&[pack!("km/git")]);
    w.reserve(&["c1", "a1", "c2", "c3", "c4", "head", "deleted"]);
    w.run(
        "partial",
        vec![
            commit("c3", "fen", &["a1", "c2"]),
            commit("a1", "yuan", &["c1"]),
        ],
    );
    let first = parent(&w, "c3", "a1", 1);
    w.run("first", vec![first]);
    let boundary = || w.one("km.git.Boundary", args!(commit:n("c3")));
    assert_eq!(
        boundary(),
        m!(declared:List(vec![oid("a1"),oid("c2")]),resolved:1,complete:false)
    );
    w.run(
        "rest",
        vec![
            commit("c1", "root", &[]),
            commit("c2", "feature", &["c1"]),
            commit("c4", "yuan", &["c3"]),
        ],
    );
    let links = vec![
        parent(&w, "c3", "c2", 2),
        parent(&w, "a1", "c1", 1),
        parent(&w, "c2", "c1", 1),
        parent(&w, "c4", "c3", 1),
    ];
    let batch = w.batch("sync-parents", links);
    w.apply(batch.clone()).unwrap();
    assert!(matches!(
        w.apply(batch).unwrap(),
        ApplyOutcome::Committed { replayed: true, .. }
    ));
    assert_eq!(field(&boundary(), "complete"), &Bool(true));
    let parents = w.get("km.git.Parents", args!(commit:n("c3")));
    assert_eq!(col(&parents, "parent"), [n("a1"), n("c2")]);
    assert_eq!(col(&parents, "position"), [Int(1), Int(2)]);
    let ancestry = |id| col(&w.get("km.git.History", args!(commit:n(id))), "commit");
    assert_eq!(ancestry("c4").len(), 5);
    assert!(!ancestry("a1").contains(&n("c2")));
    assert_eq!(
        ancestry("a1")
            .into_iter()
            .filter(|id| ancestry("c2").contains(id))
            .collect::<Vec<_>>(),
        [n("c1")]
    );
    w.reject(commit("c3", "rewrite", &[]));
    let observe = |id, at, action, target| {
        call(
            "km.git.ObserveRef",
            args!(observation:n(id),repository:"orders",name:"main",at:at,action:action,target:target),
        )
    };
    w.run(
        "refs",
        vec![
            observe("head", 1, "update", n("c3")),
            observe("deleted", 2, "delete", Null),
        ],
    );
    assert_eq!(
        col(
            &w.get(
                "km.git.References",
                args!(repository:"orders",name:"main",at:2)
            ),
            "target"
        ),
        [n("c3"), Null]
    );
    // S-46. A cached traversal or a historical data revision confers no grant.
    let mut history = query("km.git.History", args!(commit:n("c3")));
    history.at = Some(w.rev());
    assert_eq!(rows(w.ask(history.clone()).unwrap()).len(), 4);
    history.token.scope_grants.clear();
    history.token.auth_epoch += 1;
    let denied = w.ask(history.clone()).unwrap_err();
    history.params = args!(commit:n("unknown"));
    assert_eq!(denied.code, ErrorCode::NotFound);
    assert_eq!(denied, w.ask(history).unwrap_err());
}

fn definition(w: &World, id: &str, unit: &str) -> PatchOp {
    w.put(
        id,
        [
            (
                "km.api.FieldRevision",
                m!(source:"spec",revision:id,declaration:"amount",direction:"response"),
            ),
            (
                "km.api.Shape",
                m!(location:"body",path:"amount",type:"int",required:true,nullable:false),
            ),
            ("km.api.Unit", m!(code:unit)),
        ],
    )
}
fn structure() -> World {
    let w = World::new();
    let site = || ("km.api.SourceSite", m!(path:"orders.rs",symbol:"get_order"));
    w.seed(vec![definition(&w,"A","yuan"),definition(&w,"B","fen"),w.put("status",[]),w.put("C3",[]),w.put("I",[]),w.put("M1",[]),build(&w,"KM1"),
        w.put("identity",[("km.api.Field",m!(interface:"orders",fieldId:"FLD-01",direction:"response"))]),
        w.link("fa","A","identity",[("km.api.BelongsTo",m!())]),w.link("fb","B","identity",[("km.api.BelongsTo",m!())]),
        w.put("change",[("km.api.Evolution",m!(kind:"unit",scope:"shop",recordedAt:1,source:"review"))]),
        w.link("old","A","change",[("km.api.Input",m!())]),w.link("new","change","B",[("km.api.Output",m!())]),
        w.link("impl","C3","I",[("km.api.Provides",m!()),site()]),w.link("field","I","B",[("km.api.Implements",m!())]),
        w.put("call",[("km.api.Call",m!(application:"merchant",revision:"M1",site:"show:80"))]),
        w.link("call","M1","call",[("km.api.HasCall",m!()),site()]),w.link("build","KM1","M1",[("km.release.BuiltFrom",m!())]),
        w.link("read","call","A",[("km.api.Reads",m!()),("km.api.Unit",m!(code:"yuan")),("km.api.OnMissing",m!(action:"fallback")),("km.api.OnNull",m!(action:"error")),("km.api.Binding",m!(call:n("call"),definition:n("A"),location:"body",wirePath:"amount",type:"int",transform:"identity"))])]);
    for page in ["list", "detail"] {
        w.seed(vec![
            w.put(
                page,
                [(
                    "km.api.PageAction",
                    m!(application:"merchant",route:page,action:"open"),
                )],
            ),
            w.link(page, page, "call", [("km.api.Triggers", m!())]),
        ]);
    }
    w
}
#[test]
fn p02_p03_p07_p14_impact_requires_confirmed_lineage_and_separate_wire_evidence() {
    let w = structure();
    assert_eq!(
        w.get("km.api.Implementations", args!(definition:n("B"))),
        [n("C3")]
    );
    let affected = |at| {
        w.get(
            "km.api.AffectedCalls",
            args!(definition:n("B"),scope:"shop",at:at),
        )
    };
    let check = |at| {
        w.get(
            "km.api.MappedBindingCheck",
            args!(link:e("read"),target:n("B"),at:at,scope:"shop"),
        )
    };
    let evidence = |at| {
        w.one(
            "km.api.EvolutionEvidence",
            args!(definition:n("B"),scope:"shop",at:at),
        )
    };
    assert_eq!(field(&evidence(1), "confirmed"), &Bool(false));
    assert!(check(1).is_empty());
    assert_eq!(
        w.one("km.api.Identity", args!(definition:n("B"))),
        w.one("km.api.Identity", args!(definition:n("A")))
    );
    assert!(affected(2).is_empty());
    let req = w.batch(
        "mapping#1",
        vec![call(
            "km.api.Confirm",
            args!(mapping:n("change"),at:2,decision:"approved mapping"),
        )],
    );
    w.apply(req.clone()).unwrap();
    w.apply(req).unwrap();
    assert_eq!(affected(2), [n("call")]);
    assert!(affected(1).is_empty());
    assert_eq!(
        w.get(
            "km.api.Predecessors",
            args!(definition:n("B"),scope:"shop",at:2,migration:false)
        ),
        [n("A")]
    );
    assert!(w
        .get("km.api.BindingCheck", args!(link:e("read"),target:n("B")))
        .is_empty());
    let binding = check(2).pop().unwrap();
    assert_eq!(
        binding,
        m!(call:n("call"),definition:n("A"),direction:"response",wireConflict:false,unit:"conflict",missing:"fallback",nullValue:"error",transform:"identity")
    );
    w.run(
        "correction",
        vec![call(
            "km.api.Retract",
            args!(mapping:n("change"),at:4,reason:"separate field"),
        )],
    );
    assert!(affected(4).is_empty());
    assert_eq!(affected(3), [n("call")]);
    assert!(check(4).is_empty());
    assert_eq!(field(&evidence(4), "retracted"), &Bool(true));
    assert_eq!(w.get("km.api.Readers", args!(definition:n("A"))).len(), 1);
    assert!(w
        .get("km.api.Readers", args!(definition:n("status")))
        .is_empty());
    w.seed(vec![w.link("send","call","A",[("km.api.Sends",m!()),("km.api.Binding",m!(call:n("call"),definition:n("A"),location:"query",wirePath:"storeId",type:"int",transform:"encode"))])]);
    let request = w.one("km.api.BindingCheck", args!(link:e("send"),target:n("A")));
    assert_eq!(field(&request, "wireConflict"), &Bool(true));
    assert_eq!(field(&request, "missing"), &"unknown".val());
}

// Adapter fixture for the only runtime boundary that can load external
// observations. Even an unsuccessful lookup counts as a request.
struct Log {
    entries: Option<Vec<u64>>,
    requests: usize,
    hits: usize,
}
impl Log {
    fn query(&mut self, w: &World, q: QueryRequest) -> QueryOutcome {
        let out = w.ask(q).unwrap();
        let QueryOutcome::NeedsOverlay {
            continuation,
            requests,
        } = out
        else {
            return out;
        };
        let chunks = requests
            .into_iter()
            .map(|r| {
                self.requests += 1;
                let found = self
                    .entries
                    .as_ref()
                    .and_then(|log| log.get(r.evidence_ref.parse::<usize>().ok()?));
                self.hits += usize::from(found.is_some());
                OverlayChunk::Unavailable {
                    evidence_ref: r.evidence_ref,
                    reason: if found.is_some() {
                        "sample expired"
                    } else {
                        "offline or absent"
                    }
                    .into(),
                }
            })
            .collect();
        w.resume(continuation, ResumePayload::Overlays { chunks })
    }
}
#[test]
fn s44_structural_query_never_requests_detail_even_with_external_log_offline() {
    let w = structure();
    w.seed(vec![w.put("probe", [("km.api.Evidence", m!(locator:"7"))])]);
    let rev = w.rev();
    let expected = ["detail".val(), "list".val()];
    for volume in [Some(0), Some(10_000), Some(1_000_000), None] {
        let mut log = Log {
            entries: volume.map(|size| (0..size).collect()),
            requests: 0,
            hits: 0,
        };
        let mut q = query("km.api.Pages", args!(definition:n("A")));
        q.budget.max_scans = 6;
        assert_eq!(col(&rows(log.query(&w, q)), "route"), expected);
        assert_eq!(
            rows(log.query(&w, query("km.check.PageBuilds", args!(page:n("detail"))))),
            [n("KM1")]
        );
        assert_eq!(log.requests, 0);
        // Positive control: the same partition is consulted by detail queries.
        assert!(matches!(
            log.query(&w, query("km.check.Attempts", args!(evidence:n("probe")))),
            QueryOutcome::Done {
                complete: false,
                ..
            }
        ));
        assert_eq!(log.requests, 1);
        assert_eq!(log.hits, usize::from(volume.unwrap_or(0) > 7));
        assert_eq!(w.rev(), rev);
    }
}

#[test]
fn p04_p06_gray_rollback_and_distribution_are_distinct_from_actual_load() {
    let w = World::new();
    w.reserve(&["D1", "D3", "D4", "release", "c3"]);
    w.seed(vec![
        build(&w, "K1"),
        build(&w, "K3"),
        w.put(
            "attempt",
            [("km.release.Attempt", m!(requestedAt:9,outcome:"failed"))],
        ),
        w.link("source", "K3", "c3", [("km.release.BuiltFrom", m!())]),
        w.link("active", "D3", "K3", [("km.release.Serves", m!())]),
    ]);
    w.run("commit", vec![commit("c3", "tree", &[])]);
    let live = |at, traffic| {
        col(
            &w.get(
                "km.release.Candidates",
                args!(environment:"test",service:"orders",scope:traffic,at:at),
            ),
            "deployment",
        )
    };
    assert!(live(9, "*").is_empty());
    w.reject(activate("attempt", "K3", 10, "*"));
    w.run(
        "gray",
        vec![
            activate("D1", "K1", 1, "blue"),
            activate("D3", "K3", 10, "red"),
        ],
    );
    assert_eq!(live(9, "*"), [n("D1")]);
    assert_eq!(live(10, "*"), [n("D1"), n("D3")]);
    assert_eq!(live(10, "red"), [n("D3")]);
    w.run(
        "rollback",
        vec![
            call(
                "km.release.End",
                args!(segment:n("D3"),at:15,proof:"rollback"),
            ),
            activate("D4", "K1", 15, "red"),
        ],
    );
    assert_eq!(live(15, "red"), [n("D4")]);
    assert_eq!(live(14, "red"), [n("D3")]);
    assert_eq!(
        field(&w.one("km.release.Sources", args!(build:n("K3"))), "commit"),
        &n("c3")
    );
    assert_eq!(
        field(
            &w.one("km.release.Deployed", args!(commit:n("c3"),at:14)),
            "deployment"
        ),
        &n("D3")
    );
    assert!(w
        .get("km.release.Deployed", args!(commit:n("c3"),at:15))
        .is_empty());
    w.run("offer",vec![call("km.release.Distribute",args!(segment:n("release"),application:"shop",channel:"trial",scope:"*",at:11,build:n("K3")))]);
    let available = |channel| {
        w.get(
            "km.release.Available",
            args!(application:"shop",channel:channel,scope:"*",at:12),
        )
    };
    assert!(available("public").is_empty());
    assert_eq!(
        available("trial"),
        [m!(available:n("K3"),from:11,scope:"*")]
    );
}
