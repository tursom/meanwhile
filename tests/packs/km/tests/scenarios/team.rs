use super::*;
use meanwhile_index::SearchHit;

fn refunds() -> World {
    let w = World::new();
    let clause = |id: &str, days: i64, start: i64, end: i64, at: i64, approved: bool| {
        w.put(
            id,
            [
                ("km.api.Clause", m!(days:days,source:id,basis:"created")),
                ("km.api.Decision", m!(scope:"ordinary",approved:approved)),
                ("std.time_wall.EffectiveInterval", m!(start:start,end:end)),
                ("std.time_wall.ObservedAt", m!(at:at)),
            ],
        )
    };
    w.seed(vec![
        clause("A", 7, 0, 10, 1, true),
        clause("draft", 15, 10, 100, 4, false),
        clause("B", 15, 10, 100, 5, true),
        clause("C", 12, 10, 100, 20, true),
    ]);
    w.run(
        "publish",
        [("A", 7), ("draft", 15), ("B", 15), ("C", 12)]
            .map(|(id, days)| call("km.api.Publish", args!(item:n(id),days:days)))
            .into(),
    );
    w
}

#[test]
fn s01_s02_s03_early_impact_checkpoint_and_scoped_exemption() {
    let w = refunds();
    for (id, owner) in [("button", "frontend"), ("cases", "QA"), ("FAQ", "support")] {
        w.seed(vec![
            w.put(
                id,
                [(
                    "km.collab.Task",
                    m!(owner:owner,work:id,scope:"ordinary",days:7),
                )],
            ),
            w.link(id, id, "A", [("km.collab.Cites", m!())]),
        ]);
    }
    let proposal = w.get(
        "km.collab.Proposal",
        args!(previous:n("A"),proposed:n("draft")),
    );
    assert_eq!(proposal.len(), 3);
    for row in &proposal {
        assert_eq!(field(row, "approved"), &Bool(false));
        assert_eq!(field(row, "evidence"), &"A".val());
    }
    assert_eq!(
        col(&proposal, "owner"),
        ["support".val(), "frontend".val(), "QA".val()]
    );
    let notice = |id: &str, task: &str, revision: &str, decision: &str| {
        w.put(
            id,
            [(
                "km.collab.Notice",
                m!(task:n(task),revision:revision,scope:"ordinary",decision:n(decision)),
            )],
        )
    };
    w.seed(vec![
        w.put(
            "discount",
            [(
                "km.collab.Task",
                m!(owner:"sales",work:"discount",scope:"special",days:7),
            )],
        ),
        notice("soon", "button", "draft", "draft"),
        notice("now", "button", "B", "B"),
        notice("skip", "discount", "B", "B"),
        notice("next", "discount", "C", "C"),
    ]);
    let notify = |id| call("km.collab.Notify", args!(notice:n(id)));
    w.reject(notify("soon"));
    w.reject(notify("skip"));
    let messages = w.run("checkpoint", vec![notify("now")]);
    w.reject(notify("now"));
    assert_eq!(messages.len(), 1);
    assert_eq!(
        messages[0].payload,
        m!(owner:"frontend",work:"button",currentDays:7,checkFrom:8,checkThrough:15,source:"B",revision:"B")
    );
    let exempt = call(
        "km.collab.Exempt",
        args!(notice:n("skip"),revision:"B",scope:"ordinary",at:6,reviewer:"lead",reason:"special orders only"),
    );
    let mut denied = w.batch("not-approved", vec![exempt.clone()]);
    denied
        .token
        .scope_grants
        .get_mut(&scope())
        .unwrap()
        .perms
        .remove(&ActionPerm::Approve);
    assert_eq!(w.apply(denied).unwrap_err().code, ErrorCode::Unauthorized);
    w.run("exempt", vec![exempt]);
    w.reject(notify("skip"));
    assert_eq!(
        w.one("km.collab.NoticeStatus", args!(notice:n("skip"))),
        m!(revision:"B",reason:"special orders only",exempt:true)
    );
    assert_eq!(
        field(
            &w.one("km.collab.NoticeStatus", args!(notice:n("next"))),
            "exempt"
        ),
        &Bool(false)
    );
}

#[test]
fn review_is_revision_bound_and_does_not_fabricate_a_receipt() {
    let w = World::new();
    w.seed(vec![
        w.put(
            "task",
            [(
                "km.collab.Task",
                m!(owner:"QA",work:"case",scope:"shop",days:7),
            )],
        ),
        w.put(
            "policy",
            [(
                "km.collab.ReviewPolicy",
                m!(tier:"critical",effectiveFrom:3,scope:"shop",role:"release"),
            )],
        ),
        w.put("request", []),
    ]);
    let ask = |at| {
        call(
            "km.collab.AskReview",
            args!(request:n("request"),task:n("task"),policy:n("policy"),revision:"r3",at:at,kind:"global"),
        )
    };
    w.reject(ask(2));
    w.run("request-r3", vec![ask(3)]);
    w.reject(ask(4));
    assert_eq!(
        w.one("km.collab.ReviewDetails", args!(request:n("request"))),
        m!(task:n("task"),role:"release",revision:"r3",kind:"global")
    );
    assert!(w
        .get("km.collab.Handoff", args!(task:n("task"),revision:"r3"))
        .is_empty());
}

fn resolve(w: &World, cmd: CommandCall, reason: &str) -> Value {
    let before = w.rev();
    let ApplyOutcome::Suspended {
        continuation,
        barriers,
        ..
    } = w.apply(w.batch(reason, vec![cmd])).unwrap()
    else {
        panic!()
    };
    assert_eq!(w.rev(), before);
    assert_eq!(barriers.len(), 1);
    let b = &barriers[0];
    assert_eq!(b.reason, reason);
    let reply = "decision with reason".val();
    w.rt.resume_apply(
        &w.store,
        &w.plan,
        ResumeRequest {
            token: token(),
            continuation,
            payload: ResumePayload::BarrierReplies {
                replies: BTreeMap::from([(b.task_id.clone(), reply.clone())]),
            },
        },
    )
    .unwrap();
    assert_eq!(
        w.snapshot()
            .read_audit(&format!("barriers/{}/reply", b.task_id))
            .unwrap(),
        Some(reply)
    );
    b.input_slice.clone()
}

#[test]
fn s04_s05_temporal_scope_conflicts_and_audited_resolution() {
    let w = refunds();
    let snapshot = w.rev();
    let terms = |created, observed| {
        w.get(
            "km.api.Terms",
            args!(scope:"ordinary",created:created,observed:observed),
        )
    };
    assert_eq!(col(&terms(9, 12), "days"), [Int(7)]);
    assert_eq!(
        terms(10, 12),
        [m!(days:15,source:"B",basis:"created",effective:10)]
    );
    assert!(terms(10, 4).is_empty());
    assert!(w
        .get(
            "km.api.Terms",
            args!(scope:"special",created:10,observed:12)
        )
        .is_empty());
    assert_eq!(col(&terms(10, 20), "source"), ["C".val(), "B".val()]);
    assert_eq!(w.rev(), snapshot);
    assert_eq!(
        resolve(
            &w,
            call("km.collab.Review", args!(left:n("B"),right:n("C"))),
            "resolve_conflict"
        ),
        m!(left:"B",right:"C")
    );
    w.run(
        "clarify",
        vec![call(
            "km.collab.Clarify",
            args!(chosen:n("B"),rejected:n("C"),at:21,reason:"C was a draft copy"),
        )],
    );
    assert_eq!(terms(10, 20).len(), 2);
    assert_eq!(col(&terms(10, 21), "days"), [Int(15)]);
}

fn receipt(id: &str, revision: &str, kind: &str, at: i64) -> CommandCall {
    let blocked = kind == "blocked";
    call(
        "km.collab.RecordReceipt",
        args!(record:n(id),task:n("QA"),revision:revision,kind:kind,at:at,actor:"qa",source:id,reason:if blocked{"need examples"}else{""},waitingFor:if blocked{"product".val()}else{Null},due:if kind=="accepted"{Int(9)}else{Null}),
    )
}

#[test]
fn s06_s07_receipts_neither_create_promises_nor_resolve_work() {
    let w = refunds();
    w.reserve(&["QA", "old", "read", "block", "ack", "accept"]);
    let log = || w.get("km.collab.Handoff", args!(task:n("QA"),revision:"B"));
    w.run(
        "read",
        vec![
            receipt("old", "A", "confirmed", 1),
            receipt("read", "B", "read", 5),
        ],
    );
    assert_eq!(col(&log(), "kind"), ["read".val()]);
    w.run("block", vec![receipt("block", "B", "blocked", 6)]);
    assert_eq!(col(&log(), "due"), [Null, Null]);
    assert_eq!(field(&log()[1], "waitingFor"), &"product".val());
    w.run(
        "accepted",
        vec![
            receipt("ack", "B", "confirmed", 7),
            receipt("accept", "B", "accepted", 8),
        ],
    );
    let assertion = |id: &str, allows: bool| {
        w.put(
            id,
            [(
                "km.collab.Assertion",
                m!(task:n("QA"),revision:"B",source:id,day:8,allows:allows),
            )],
        )
    };
    w.seed(vec![
        assertion("case:42", false),
        assertion("case:43", true),
    ]);
    let inspect = |id| args!(assertion:n(id),decision:n("B"));
    assert_eq!(field(&log()[3], "due"), &Int(9));
    assert_eq!(
        field(
            &w.one("km.collab.InspectCase", inspect("case:42")),
            "conflict"
        ),
        &Bool(true)
    );
    assert_eq!(
        resolve(
            &w,
            call("km.collab.Challenge", inspect("case:42")),
            "conflicting_case"
        ),
        m!(case:"case:42",day:8,decision:"B")
    );
    assert_eq!(
        field(
            &w.one("km.collab.InspectCase", inspect("case:43")),
            "conflict"
        ),
        &Bool(false)
    );
    w.reject(call("km.collab.Challenge", inspect("case:43")));
}

#[test]
fn s08_lexical_semantic_and_graph_verification() {
    let w = refunds();
    let note = |id| w.put(id, [("km.api.Summary", m!(title:"",body:"复盘"))]);
    let lesson = |id| {
        w.put(
            id,
            [(
                "km.api.Retrospective",
                m!(source:id,basis:"paid",method:"跨午夜分组重放",outcome:"旧单不变"),
            )],
        )
    };
    w.seed(vec![
        note("note"),
        note("semantic"),
        note("unverified"),
        lesson("past"),
        lesson("related"),
        w.link("a", "note", "past", [("km.api.Documents", m!())]),
        w.link("b", "semantic", "related", [("km.api.Documents", m!())]),
    ]);
    w.run(
        "index",
        vec![call(
            "km.api.Describe",
            args!(item:n("note"),title:"延期后老单也变了"),
        )],
    );
    let search = || {
        let QueryOutcome::NeedsSearch {
            continuation,
            requests,
        } = w
            .ask(query(
                "km.api.Lessons",
                args!(text:"怎么避免延期后老单也变了",current:n("B")),
            ))
            .unwrap()
        else {
            panic!()
        };
        assert_eq!(requests[0].authorized_scopes, [scope()]);
        assert_eq!(requests[0].snapshot_rev, w.rev());
        continuation
    };
    let hits = ["unverified", "missing", "semantic", "semantic"].map(|id| SearchHit {
        entity: entity(n(id)),
        score_micros: 1000000,
    });
    let response = w.resume(
        search(),
        ResumePayload::Search {
            chunks: vec![SearchChunk::Loaded {
                search_index: "km.api.notes".into(),
                indexed_rev: w.rev(),
                hits: hits.into(),
            }],
        },
    );
    let found = rows(response);
    assert_eq!(found.len(), 2);
    for id in ["past", "related"] {
        assert!(found.contains(&m!(source:id,historical:"paid",current:"created",different:true,validation:"跨午夜分组重放",outcome:"旧单不变")));
    }
    let QueryOutcome::Done {
        data: List(fallback),
        complete: false,
        degraded: Some(_),
        ..
    } = w.resume(
        search(),
        ResumePayload::Search {
            chunks: vec![SearchChunk::Unavailable {
                search_index: "km.api.notes".into(),
                reason: "offline".into(),
            }],
        },
    )
    else {
        panic!()
    };
    assert_eq!(col(&fallback, "source"), ["past".val()]);
}

#[test]
fn s09_accepted_count_is_always_local() {
    let w = World::new();
    let audience = |name| ("km.collab.Audience", m!(audience:name));
    for id in ["group", "QA", "yes", "no"] {
        w.seed(vec![w.put(id, [audience("local")])]);
    }
    let link = |id| {
        w.link(
            id,
            "group",
            id,
            [("km.collab.Submitted", m!()), audience("local")],
        )
    };
    w.seed(vec![link("yes"), link("no")]);
    w.run(
        "receipts",
        vec![
            receipt("yes", "B", "accepted", 1),
            receipt("no", "B", "read", 2),
        ],
    );
    let count = || {
        let mut q = query("km.collab.Accepted", args!(group:n("group")));
        q.token.scope_grants.get_mut(&scope()).unwrap().allowed_tags = Some(BTreeMap::from([(
            "audience".into(),
            ["local".into()].into(),
        )]));
        rows(w.ask(q).unwrap())
    };
    let before = count();
    assert_eq!(before, [m!(accepted:1,coverage:"authorized_only")]);
    w.seed(vec![w.put("secret", [audience("hidden")]), link("secret")]);
    w.run("hidden", vec![receipt("secret", "B", "accepted", 3)]);
    assert_eq!(
        field(
            &w.one("km.collab.Accepted", args!(group:n("group"))),
            "accepted"
        ),
        &Int(2)
    );
    assert_eq!(count(), before);
}
