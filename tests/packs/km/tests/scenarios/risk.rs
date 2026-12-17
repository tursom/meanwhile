use super::*;

fn tag(s: &str) -> (&'static str, Value) {
    ("km.collab.Audience", m!(audience:s))
}
fn limited() -> AuthorityToken {
    let mut t = reader();
    t.scope_grants.get_mut(&scope()).unwrap().allowed_tags = Some(BTreeMap::from([(
        "audience".into(),
        ["local".into()].into(),
    )]));
    t
}
fn local_query(name: &str, params: Fields) -> QueryRequest {
    let mut q = query(name, params);
    q.token = limited();
    q
}
fn group() -> Fields {
    args!(round:"PR42",revision:"B")
}
fn risk(scopes: i64) -> World {
    let w = World::new();
    w.seed(vec![
        build(&w, "M1"),
        build(&w, "K3"),
        w.put("D3", []),
        w.put("detail", []),
        w.put("B", []),
        w.put(
            "round",
            [(
                "km.collab.DebugRound",
                m!(openedAt:0,sourceKey:"PR42",baseline:"A",environment:"test"),
            )],
        ),
        w.put(
            "risk",
            [
                tag("global"),
                (
                    "km.collab.RiskItem",
                    m!(
                        key:"orders/task/amount/display", expectedScopes:scopes, episode:1,
                        revision:0, state:"new", reason:"", pendingSync:false
                    ),
                ),
            ],
        ),
    ]);
    w.run("deploy", vec![activate("D3", "K3", 5, "*")]);
    w
}
fn add(w: &World, id: &str, audience: &str, state: &str) {
    w.seed(vec![
        w.put(
            id,
            [
                tag(audience),
                (
                    "km.check.Retest",
                    m!(
                        frontend:n("M1"), page:n("detail"), agreement:n("B"), environment:"test",
                        service:"orders", flag:"true", expected:"¥123.00"
                    ),
                ),
            ],
        ),
        w.link(id, "risk", id, [tag(audience), ("km.collab.Affects", m!())]),
    ]);
    w.run(
        &format!("register-{id}"),
        vec![call(
            "km.collab.RegisterImpact",
            args!(
                impact:n(id), risk:n("risk"), round:n("round"), revision:"B", scope:id,
                caller:id, assertion:"display", state:state, at:0, proof:"pilot"
            ),
        )],
    );
}
fn route(w: &World, id: &str, from: &str, to: &str, cost: i64) -> PatchOp {
    w.link(
        id,
        from,
        to,
        [tag("local"), ("km.collab.Route", m!(cost:cost))],
    )
}

#[test]
fn s10_s55_input_redaction_precedes_score_sort_paging_and_budget() {
    let w = risk(4);
    add(&w, "A", "local", "recovered");
    add(&w, "B-app", "local", "recovered");
    w.seed(vec![route(&w, "slow", "A", "B-app", 10)]);
    let capture = || {
        let mut progress = local_query("km.collab.LocalProgress", group());
        progress.budget.max_scans = 2;
        let visible = rows(w.ask(progress).unwrap());
        assert_eq!(col(&visible, "caller"), ["A".val(), "B-app".val()]);
        assert_eq!(
            col(&visible, "coverage"),
            ["authorized_only".val(), "authorized_only".val()]
        );
        assert!(rows(w.ask(local_query("km.collab.Pending", group())).unwrap()).is_empty());
        let issues = local_query(
            "km.collab.CallerIssues",
            args!(round:"PR42",revision:"B",caller:"A"),
        );
        assert_eq!(
            rows(w.ask(issues).unwrap()),
            [m!(assertion:"display",scope:"A",state:"recovered",evidence:"pilot")]
        );
        let pages = ["", "A", "B-app"].map(|after| {
            let q = local_query(
                "km.collab.NextCaller",
                args!(round:"PR42",revision:"B",after:after),
            );
            let QueryOutcome::Done { data, complete, .. } = w.ask(q).unwrap() else {
                panic!()
            };
            (data, complete)
        });
        assert_eq!(pages[0], (List(vec![visible[0].clone()]), false));
        assert_eq!(pages[1], (List(vec![visible[1].clone()]), true));
        assert_eq!(pages[2], (List(vec![]), true));
        let mut paths = local_query("km.collab.Routes", args!(origin:n("A")));
        paths.budget.max_scans = 1;
        let paths = rows(w.ask(paths).unwrap());
        assert!(paths.contains(&m!(entity:n("B-app"),score:10)));
        (visible, pages, paths)
    };
    let reference = capture();
    add(&w, "0-secret", "hidden", "open");
    add(&w, "Z", "hidden", "open");
    w.seed(vec![
        route(&w, "first", "A", "0-secret", 1),
        route(&w, "last", "0-secret", "B-app", 1),
    ]);
    assert_eq!(w.get("km.collab.LocalProgress", group()).len(), 4);
    assert!(w
        .get("km.collab.Routes", args!(origin:n("A")))
        .contains(&m!(entity:n("B-app"),score:2)));
    assert_eq!(capture(), reference);
}

fn change(impact: &str, record: &str, at: i64, state: &str, episode: i64) -> CommandCall {
    call(
        "km.collab.Escalate",
        args!(record:n(record),impact:n(impact),observed:at,received:at+1,state:state,proof:record,episode:episode),
    )
}
fn status(w: &World) -> Value {
    w.one("km.collab.Risk", args!(item:n("risk")))
}
fn verify(w: &World, id: &str, at: i64, actual: &str) -> ApplyRequest {
    verify_for(w, "A", id, at, actual)
}
fn verify_for(w: &World, impact: &str, id: &str, at: i64, actual: &str) -> ApplyRequest {
    let mut req = w.batch(
        id,
        vec![call(
            "km.check.Verify",
            args!(impact:n(impact),record:n(id),deployment:n("D3"),sample:Ref(local(9,"sample"))),
        )],
    );
    req.batch.overlays.push(EphemeralBatch{overlay_id:OverlayId(9),authority_scope:scope(),nodes:vec![w.node("sample",[("km.check.Correlation",m!(mode:"live",page:n("detail"),loaded:n("M1"),hit:n("D3"),request:id,adopted:1,evaluated:"true",target:"test",observedAt:at,actual:actual))])],edges:vec![],anchor_edges:vec![]});
    req
}
fn recover(id: &str, impact: &str, result: &str, episode: i64, ended: bool) -> CommandCall {
    call(
        "km.check.Recover",
        args!(impact:n(impact),record:n(id),result:n(result),received:20,episode:episode,oldTrafficEnded:ended),
    )
}
fn results(w: &World) -> Vec<Value> {
    w.get(
        "km.check.Results",
        args!(frontend:n("M1"),deployment:n("D3"),page:n("detail"),agreement:n("B"),assertion:"display"),
    )
}
fn open_risk() -> World {
    let w = risk(1);
    add(&w, "A", "local", "open");
    w.reserve(&["opening", "pass", "fail", "later", "recovery"]);
    w.run("open", vec![change("A", "opening", 6, "open", 1)]);
    w
}
fn replay(w: &World, req: ApplyRequest) {
    let rev = w.rev();
    assert!(matches!(
        w.apply(req).unwrap(),
        ApplyOutcome::Committed { replayed: true, .. }
    ));
    assert_eq!(w.rev(), rev);
}

#[test]
fn recover_requires_the_latest_result_despite_redelivery() {
    let w = open_risk();
    let opened = status(&w);
    let pass = verify(&w, "pass", 8, "¥123.00");
    w.apply(pass.clone()).unwrap();
    let fail = verify(&w, "fail", 9, "¥12,300.00");
    w.apply(fail.clone()).unwrap();
    replay(&w, pass);
    assert_eq!(col(&results(&w), "verdict"), ["pass".val(), "fail".val()]);
    w.reject(recover("recovery", "A", "pass", 1, true));
    assert_eq!(status(&w), opened);
    assert_eq!(field(&opened, "active"), &Bool(true));
    assert_eq!(w.get("km.collab.Pending", group()).len(), 1);

    w.apply(verify(&w, "later", 10, "¥123.00")).unwrap();
    replay(&w, fail);
    w.reject(recover("recovery", "A", "pass", 1, true));
    w.run("close", vec![recover("recovery", "A", "later", 1, true)]);
    assert_eq!(field(&status(&w), "active"), &Bool(false));
    assert_eq!(
        col(&w.get("km.collab.History", args!(impact:n("A"))), "proof"),
        ["opening".val(), "later".val()]
    );
}

#[test]
fn recover_rejects_tied_observations_in_either_order_until_a_new_pass() {
    for failure_first in [false, true] {
        let w = open_risk();
        let mut samples = [("pass", "¥123.00"), ("fail", "¥12,300.00")];
        if failure_first {
            samples.reverse();
        }
        for (id, actual) in samples {
            w.apply(verify(&w, id, 8, actual)).unwrap();
        }
        w.reject(recover("recovery", "A", "pass", 1, true));
        w.apply(verify(&w, "later", 9, "¥123.00")).unwrap();
        w.run("close", vec![recover("recovery", "A", "later", 1, true)]);
        assert_eq!(field(&status(&w), "state"), &"recovered".val());
    }
}

#[test]
fn recover_checks_same_batch_evidence_and_keeps_late_failures_as_history() {
    let w = open_risk();
    w.apply(verify(&w, "pass", 9, "¥123.00")).unwrap();
    let close = recover("recovery", "A", "pass", 1, true);
    for (close_at, observed) in [(1, 10), (0, 10), (0, 9)] {
        let mut batch = verify(&w, "fail", observed, "¥12,300.00");
        batch.batch.commands.insert(close_at, close.clone());
        let rev = w.rev();
        assert_eq!(w.apply(batch).unwrap_err().code, ErrorCode::GuardRejected);
        assert_eq!(w.rev(), rev);
        assert_eq!(col(&results(&w), "proof"), ["pass".val()]);
    }

    let mut late = verify(&w, "later", 8, "¥12,300.00");
    late.batch.commands.push(close);
    w.apply(late).unwrap();
    assert_eq!(col(&results(&w), "verdict"), ["fail".val(), "pass".val()]);
    assert_eq!(field(&status(&w), "state"), &"recovered".val());
}

#[test]
fn recover_cannot_relabel_a_previous_episode_pass_after_a_late_reopening() {
    let w = open_risk();
    w.reserve(&["again", "prior", "second"]);
    w.apply(verify(&w, "pass", 8, "¥123.00")).unwrap();
    w.run("close", vec![recover("recovery", "A", "pass", 1, true)]);
    // A later observation was already attributed to episode 1 when the reopening arrived.
    w.apply(verify(&w, "prior", 12, "¥123.00")).unwrap();
    w.run("reopen", vec![change("A", "again", 10, "open", 2)]);
    w.reject(recover("second", "A", "prior", 2, true));
    w.apply(verify(&w, "fail", 10, "¥12,300.00")).unwrap();
    let mut confirmed = verify(&w, "later", 11, "¥123.00");
    confirmed
        .batch
        .commands
        .push(recover("second", "A", "later", 2, true));
    w.apply(confirmed.clone()).unwrap();
    replay(&w, confirmed);
    assert_eq!(field(&status(&w), "state"), &"recovered".val());
}

#[test]
fn p05_p07_p09_p15_replay_retest_recurrence_and_stale_external_close() {
    let w = risk(1);
    add(&w, "A", "local", "open");
    w.reserve(&[
        "failure", "fix", "pass", "fail", "recovery", "late", "again", "invalid",
    ]);
    let fail = w.batch("CI/failure/1", vec![change("A", "failure", 6, "open", 1)]);
    let ApplyOutcome::Committed { deliveries, .. } = w.apply(fail.clone()).unwrap() else {
        panic!()
    };
    assert_eq!(deliveries.len(), 1);
    assert!(matches!(
        w.apply(fail).unwrap(),
        ApplyOutcome::Committed { replayed: true, .. }
    ));
    assert_eq!(w.snapshot().read_inbox(&scope(), 0, 10).unwrap().len(), 1);
    assert_eq!(field(&status(&w), "state"), &"open".val());
    w.run("candidate", vec![change("A", "fix", 7, "retest", 1)]);
    assert_eq!(field(&status(&w), "state"), &"retest".val());
    assert_eq!(w.get("km.collab.Pending", group()).len(), 1);
    for (key, bad) in [
        ("mode", "mock".val()),
        ("loaded", Null),
        ("adopted", Int(0)),
        ("adopted", Int(2)),
        ("target", "prod".val()),
        ("evaluated", Null),
        ("hit", Null),
    ] {
        let mut req = verify(&w, "invalid", 8, "¥123.00");
        let Map(sample) = req.batch.overlays[0].nodes[0]
            .components
            .values_mut()
            .next()
            .unwrap()
        else {
            panic!()
        };
        sample.insert(key.into(), bad);
        assert_eq!(
            w.apply(req).unwrap_err().code,
            ErrorCode::GuardRejected,
            "{key}"
        );
    }
    w.apply(verify(&w, "fail", 8, "¥12,300.00")).unwrap();
    w.reject(recover("recovery", "A", "fail", 1, true));
    let pass = verify(&w, "pass", 9, "¥123.00");
    w.apply(pass.clone()).unwrap();
    assert_eq!(col(&results(&w), "verdict"), ["fail".val(), "pass".val()]);
    w.reject(recover("recovery", "A", "pass", 1, false));
    w.run("recover", vec![recover("recovery", "A", "pass", 1, true)]);
    let restored = status(&w);
    assert_eq!(
        restored,
        m!(key:"orders/task/amount/display",state:"recovered",episode:1,revision:3,pendingSync:true,active:false)
    );
    assert!(w.get("km.collab.Pending", group()).is_empty());
    w.run("late",vec![call("km.collab.ArchiveLate",args!(impact:n("A"),record:n("late"),observed:5,received:21,proof:"old",state:"open",episode:1))]);
    w.apply(pass).unwrap();
    assert_eq!(status(&w), restored);
    assert_eq!(
        w.run("recurrence", vec![change("A", "again", 22, "open", 2)])
            .len(),
        1
    );
    assert_eq!(field(&status(&w), "episode"), &Int(2));
    w.reject(recover("invalid", "A", "pass", 1, true));
    let sync = |episode, revision| {
        call(
            "km.collab.Synced",
            args!(item:n("risk"),episode:episode,revision:revision),
        )
    };
    w.reject(sync(1, 3));
    w.run("synced", vec![sync(2, 4)]);
    assert_eq!(field(&status(&w), "pendingSync"), &Bool(false));
    assert_eq!(
        col(&w.get("km.collab.History", args!(impact:n("A"))), "proof"),
        [
            "old".val(),
            "failure".val(),
            "fix".val(),
            "pass".val(),
            "again".val()
        ]
    );
}

#[test]
fn s56_local_recovery_after_global_warmup_never_closes_other_scope() {
    let w = risk(2);
    add(&w, "A", "local", "open");
    w.reserve(&["first", "pass", "z-fail", "restore", "other", "except"]);
    w.reject(change("A", "first", 6, "open", 1)); // missing responsibility scope
    add(&w, "Z", "hidden", "open");
    w.run("open", vec![change("A", "first", 6, "open", 1)]);
    w.apply(verify(&w, "pass", 8, "¥123.00")).unwrap();
    w.apply(verify_for(&w, "Z", "z-fail", 9, "¥12,300.00"))
        .unwrap();
    assert_eq!(col(&results(&w), "verdict"), ["pass".val(), "fail".val()]);
    w.reject(recover("other", "Z", "pass", 1, true));
    w.run("restore", vec![recover("restore", "A", "pass", 1, true)]);
    assert_eq!(field(&status(&w), "active"), &Bool(true));
    assert_eq!(
        col(&w.get("km.collab.Pending", group()), "caller"),
        ["Z".val()]
    );
    let local = || {
        rows(
            w.ask(local_query("km.collab.LocalProgress", group()))
                .unwrap(),
        )
    };
    let before = local();
    assert_eq!(
        before,
        [
            m!(caller:"A",scope:"A",state:"recovered",pending:false,reason:"pass",coverage:"authorized_only")
        ]
    );
    assert!(rows(w.ask(local_query("km.collab.Pending", group())).unwrap()).is_empty());
    assert_eq!(
        w.ask(local_query("km.collab.Risk", args!(item:n("risk"))))
            .unwrap_err()
            .code,
        ErrorCode::NotFound
    );
    w.run(
        "exception",
        vec![call(
            "km.collab.AcceptRisk",
            args!(impact:n("Z"),record:n("except"),at:10,reason:"approved exception"),
        )],
    );
    assert_eq!(field(&status(&w), "state"), &"exception".val());
    assert_eq!(before, local());
}

#[test]
fn s57_reauthorize_at_handoff_no_placeholder_and_no_stale_resume() {
    let w = risk(1);
    add(&w, "A", "local", "open");
    w.reserve(&["alert"]);
    let inbox = w.run("enqueue", vec![change("A", "alert", 6, "open", 1)]);
    assert_eq!(inbox.len(), 1);
    let q = local_query("km.collab.Notification", args!(impact:n("A"),proof:"alert"));
    assert_eq!(rows(w.ask(q.clone()).unwrap()), [inbox[0].payload.clone()]);
    let search = local_query("km.api.Grounded", args!(text:"old",created:1));
    let QueryOutcome::NeedsSearch { continuation, .. } = w.ask(search).unwrap() else {
        panic!()
    };
    let mut fresh = q;
    fresh.token.auth_epoch += 1;
    fresh.token.scope_grants.clear();
    let resume = ResumeRequest {
        continuation,
        token: fresh.token.clone(),
        payload: ResumePayload::Search { chunks: vec![] },
    };
    assert_eq!(
        w.rt.resume_query(&w.store, &w.plan, resume)
            .unwrap_err()
            .code,
        ErrorCode::AuthEpochExpired
    );
    assert_eq!(w.ask(fresh).unwrap_err().code, ErrorCode::NotFound);
}
