use super::*;

fn require(id: &str) -> CommandCall {
    call(
        "km.check.Require",
        args!(item:n(id),trigger:"merge",due:4,candidate:n("K2"),baseline:n("K1"),field:n("amount"),fixture:"example-1",conditions:"yuan/paid",scope:"shop"),
    )
}
fn compare(id: &str, at: i64, conditions: &str, after: i64) -> CommandCall {
    call(
        "km.check.Compare",
        args!(record:n(id),item:n("must"),example:n("truth"),before:123,after:after,baselineConditions:"yuan/paid",conditions:conditions,proof:id,at:at),
    )
}
fn summarize(at: i64, rev: &str) -> CommandCall {
    call(
        "km.check.Summarize",
        args!(summary:n("summary"),candidate:n("K2"),scope:"shop",expected:2,at:at,revision:rev),
    )
}
fn manifest() -> World {
    let w = World::new();
    w.reserve(&["must", "skipped", "summary", "different", "rerun"]);
    w.seed(vec![build(&w,"K1"),build(&w,"K2"),
        w.put("M1",[("km.api.Call",m!(application:"shop",revision:"M1",site:"detail:77"))]),
        w.put("amount",[("km.api.FieldRevision",m!(source:"contract",revision:"A",declaration:"amount",direction:"response")),("km.api.Unit",m!(code:"yuan"))]),
        w.link("read","M1","amount",[("km.api.Reads",m!())]),
        w.put("truth",[("km.check.Example",m!(fixtureRevision:"example-1",field:n("amount"),businessValue:123,unit:"yuan",expected:123,source:"approved A"))]),
        w.put("ci-failure",[("km.api.Evidence",m!(locator:"R7")),("km.collab.Evidence",m!(source:"CI",externalId:"failure",revision:"1",capturedAt:6))]),
        w.link("one","summary","must",[("km.check.Covers",m!())]),w.link("two","summary","skipped",[("km.check.Covers",m!())])]);
    w.run(
        "manifest",
        vec![require("must"), require("skipped"), summarize(1, "r1")],
    );
    w
}

#[test]
fn s47_p08_replay_lag_missing_obligation_and_expired_trace() {
    let w = manifest();
    let coverage = |rev, through| {
        w.one(
            "km.check.Summary",
            args!(summary:n("summary"),revision:rev,through:through),
        )
    };
    let obligations = || {
        w.get(
            "km.check.Obligations",
            args!(candidate:n("K2"),scope:"shop"),
        )
    };
    let comparisons = || w.get("km.check.Comparisons", args!(item:n("must")));
    assert_eq!(
        col(&obligations(), "status"),
        ["missing".val(), "missing".val()]
    );
    w.run(
        "incomparable",
        vec![compare("different", 3, "different flag", 12300)],
    );
    assert_eq!(field(&comparisons()[0], "changed"), &Null);
    let event = w.batch(
        "CI/failure/1",
        vec![compare("ci-failure", 6, "yuan/paid", 12300)],
    );
    w.apply(event.clone()).unwrap();
    let at = w.rev();
    assert!(matches!(
        w.apply(event.clone()).unwrap(),
        ApplyOutcome::Committed { replayed: true, .. }
    ));
    assert_eq!(w.rev(), at);
    let mut conflict = event;
    conflict.batch.commands[0]
        .args
        .insert("after".into(), Int(123));
    assert_eq!(
        w.apply(conflict).unwrap_err().code,
        ErrorCode::IdempotencyConflict
    );
    assert_eq!(
        col(&obligations(), "status"),
        ["fail".val(), "missing".val()]
    );
    assert_eq!(field(&coverage("r2", 6), "complete"), &Bool(false));
    assert_eq!(field(&coverage("r2", 6), "asOf"), &Int(1));
    w.run("summary", vec![summarize(6, "r2")]);
    assert_eq!(
        coverage("r2", 6),
        m!(asOf:6,revision:"r2",expected:2,checked:1,missing:1,failed:1,complete:false)
    );
    let historical = comparisons();
    assert_eq!(historical.len(), 2);
    assert!(w
        .get("km.check.DeltaReaders", args!(record:n("different")))
        .is_empty());
    assert_eq!(
        w.one("km.check.DeltaReaders", args!(record:n("ci-failure"))),
        m!(call:n("M1"),application:"shop",site:"detail:77",proof:"ci-failure")
    );
    assert_eq!(
        historical[1],
        m!(candidate:n("K2"),baseline:n("K1"),before:123,after:12300,changed:true,verdict:"fail",proof:"ci-failure")
    );
    let QueryOutcome::NeedsOverlay { continuation, .. } = w
        .ask(query("km.check.Attempts", args!(evidence:n("ci-failure"))))
        .unwrap()
    else {
        panic!()
    };
    let response = w.resume(
        continuation,
        ResumePayload::Overlays {
            chunks: vec![OverlayChunk::Unavailable {
                evidence_ref: "R7".into(),
                reason: "expired".into(),
            }],
        },
    );
    assert!(matches!(response,QueryOutcome::Done{data:List(v),complete:false,..} if v.is_empty()));
    assert_eq!(comparisons(), historical);
    w.run(
        "rerun",
        vec![compare("rerun", 9, "yuan/paid", 123), summarize(9, "r3")],
    );
    assert_eq!(
        coverage("r3", 9),
        m!(asOf:9,revision:"r3",expected:2,checked:1,missing:1,failed:0,complete:false)
    );
    assert_eq!(comparisons().len(), 3);
    assert_eq!(comparisons()[1], historical[1]);
    let mut q = query("km.check.Comparisons", args!(item:n("must")));
    q.at = Some(at);
    assert_eq!(rows(w.ask(q.clone()).unwrap()), historical);
    q.token.scope_grants.clear();
    assert_eq!(w.ask(q).unwrap_err().code, ErrorCode::NotFound);
}

fn plans() -> World {
    let w = World::new();
    w.reserve(&[
        "amount",
        "fen",
        "reminder",
        "old-reminder",
        "review",
        "shared",
        "unknown",
    ]);
    let plan = |id, start, due| {
        w.put(id,[("km.api.Coexistence",m!(effectiveFrom:start,scope:"shop",consistencyRule:"integer yuan",legacy:n("amount"),replacement:n("fen"),scale:100)),("km.api.Sunset",m!(plannedAt:due,zone:"Asia/Shanghai",observationDays:7))])
    };
    w.seed(vec![plan("original", 0, 10), plan("postponed", 3, 24)]);
    w
}

#[test]
fn p11_dual_assertions_independent_truth_and_no_missing_zero_coercion() {
    let w = plans();
    let check = |old, new, truth, parser| {
        w.one("km.check.DualField",args!(plan:n("original"),at:1,oldValue:old,newValue:new,truth:truth,oldParser:parser,newParser:true))
    };
    let verdict = |old, new, consistent| m!(legacy:old,replacement:new,consistent:consistent,rule:"integer yuan");
    assert_eq!(
        check(Int(123), Int(12300), 123, true),
        verdict(true, true, true)
    );
    assert_eq!(
        check(Int(123), Int(123), 123, true),
        verdict(true, false, false)
    );
    assert_eq!(
        check(Int(47), Int(4700), 123, true),
        verdict(false, false, true)
    );
    assert_eq!(check(Int(0), Int(0), 0, true), verdict(true, true, true));
    assert_eq!(check(Null, Int(0), 0, true), verdict(false, true, false));
    assert_eq!(
        check(Int(123), Int(12300), 123, false),
        verdict(false, true, true)
    );
}

#[test]
fn p12_reminders_extension_and_removal_require_full_reachable_set() {
    let w = plans();
    let countdown = |id, at| w.get("km.api.Countdown", args!(plan:n(id),at:at));
    let remind = |id| {
        call(
            "km.api.Remind",
            args!(milestone:n(id),plan:n("original"),owner:"shop",days:7,at:3),
        )
    };
    assert_eq!(
        countdown("original", 3),
        [m!(days:7,due:false,scheduled:true)]
    );
    assert_eq!(w.run("week", vec![remind("reminder")]).len(), 1);
    w.reject(remind("reminder"));
    w.run(
        "extension",
        vec![call(
            "km.api.Extend",
            args!(plan:n("original"),replacement:n("postponed"),at:3,reason:"review pending"),
        )],
    );
    w.reject(remind("old-reminder"));
    assert!(countdown("original", 3).is_empty());
    assert_eq!(countdown("original", 2).len(), 1);
    assert_eq!(
        countdown("postponed", 3),
        [m!(days:21,due:false,scheduled:true)]
    );
    w.seed(vec![w.put("assessment",[("km.check.Migration",m!(plan:n("postponed"),caller:"shop",assessedAt:20,readMode:"new_only",withoutLegacyVerdict:"pass",rollbackSafe:true,observedDays:8))]),w.link("shop","postponed","assessment",[("km.check.Supports",m!())])]);
    let assess = |id, independent, expected| {
        call(
            "km.check.AssessRemoval",
            args!(assessment:n(id),plan:n("postponed"),at:24,expected:expected,independent:independent,allChannels:false),
        )
    };
    let review = |id| {
        w.one(
            "km.check.RemovalReview",
            args!(assessment:n(id),plan:n("postponed"),at:24),
        )
    };
    w.run(
        "checks",
        vec![assess("review", true, 1), assess("shared", false, 1)],
    );
    assert_eq!(review("review"), m!(verified:1,recommend:true));
    assert_eq!(review("shared"), m!(verified:1,recommend:false));
    w.seed(vec![
        w.put("unverified", []),
        w.link(
            "other",
            "postponed",
            "unverified",
            [("km.check.Supports", m!())],
        ),
    ]);
    w.run("check-new-support", vec![assess("unknown", true, 2)]);
    assert_eq!(review("unknown"), m!(verified:1,recommend:false));
    let modes = w.get("km.check.MigrationStatus", args!(plan:n("postponed"),at:24));
    assert_eq!(col(&modes, "mode"), ["new_only".val(), "unknown".val()]);
    assert_eq!(
        countdown("postponed", 25),
        [m!(days:-1,due:true,scheduled:true)]
    );
    assert!(w
        .snapshot()
        .read_node(&scope(), &NodeId("amount".into()))
        .unwrap()
        .is_some());
}
