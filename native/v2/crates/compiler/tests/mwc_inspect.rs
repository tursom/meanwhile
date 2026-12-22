//! Black-box tests: both outputs must come from the same validated local writes.
use meanwhile_blueprint::mw::Document;
use std::io::Write;
use std::process::{Command, Output, Stdio};

fn run(args: &[&str], source: &str) -> Output {
    let mut child = Command::new(env!("CARGO_BIN_EXE_mwc"))
        .args(args)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    child
        .stdin
        .take()
        .unwrap()
        .write_all(source.as_bytes())
        .unwrap();
    child.wait_with_output().unwrap()
}

fn ok(args: &[&str], source: &str) -> String {
    let out = run(args, source);
    assert!(
        out.status.success(),
        "{}",
        String::from_utf8_lossy(&out.stderr)
    );
    String::from_utf8(out.stdout).unwrap()
}

// Reuse the authoring JSON decoder; no additional dev dependencies.
fn facts(source: &str, field: &str) -> Document {
    let json = ok(&["inspect", "-", "--field", field], source);
    Document::from_source(
        &format!(r#"{{"pack":{{"id":"test"}},"facts":{json}}}"#),
        "json",
    )
    .unwrap()
}

#[test]
fn withdrawal_checks_require_an_exhaustive_cross_pack_match() {
    let source = include_str!("../../../../../docs/v2/examples/withdrawal_checks.mw");
    let args = [
        "check",
        "-",
        "--dep",
        concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/../../../../docs/v2/examples/withdrawal.mw"
        ),
    ];
    ok(&args, source);
    let missing = run(&args, &source.replacen(" | .failed", "", 1));
    let message = String::from_utf8(missing.stderr).unwrap();
    assert!(
        !missing.status.success() && message.contains("non-exhaustive match"),
        "{message}"
    );
}

#[test]
fn withdrawal_gives_eight_candidates_from_six_entries() {
    let source = include_str!("../../../../../docs/v2/examples/withdrawal.mw");
    let report = facts(source, "Withdrawal.status");
    let facts = &report.doc["facts"];
    assert_eq!(facts["states"].as_array().unwrap().len(), 5);
    let finals: Vec<_> = facts["candidate_finals"]
        .as_array()
        .unwrap()
        .iter()
        .map(|s| s.as_str().unwrap())
        .collect();
    assert_eq!(finals, ["paid", "rejected"]);
    assert_eq!(facts["unresolved"].as_array().unwrap().len(), 0);
    let transitions = facts["transitions"].as_array().unwrap();
    let triples: Vec<_> = transitions
        .iter()
        .map(|t| {
            (
                t["action"].as_str().unwrap(),
                t["from"].as_str(),
                t["to"].as_str().unwrap(),
            )
        })
        .collect();
    assert_eq!(
        triples,
        [
            ("SubmitWithdrawal", None, "pending"),
            ("RejectWithdrawal", Some("pending"), "rejected"),
            ("StartPayout", Some("failed"), "processing"),
            ("StartPayout", Some("pending"), "processing"),
            ("RecordPayoutFailure", Some("processing"), "failed"),
            ("RecordPayoutSuccess", Some("processing"), "paid"),
            ("ConfirmOfflinePayment", Some("failed"), "paid"),
            ("ConfirmOfflinePayment", Some("pending"), "paid"),
        ]
    );
    let span = &transitions[0]["span"];
    let start = span["start"].as_u64().unwrap() as usize;
    let end = span["end"].as_u64().unwrap() as usize;
    assert_eq!(&source[start..end], "node");
    assert_eq!(transitions[0]["entity"], "order");
    let entries = facts["entries"].as_array().unwrap();
    assert_eq!(
        entries
            .iter()
            .filter(|e| e["on"] == "PaymentConfirmed")
            .count(),
        3
    );
    let manual = entries
        .iter()
        .find(|e| e["name"] == "ConfirmOfflinePayment")
        .unwrap();
    assert_eq!(
        manual["events"][0]["statement"]["occurrence"],
        "PaymentConfirmed"
    );
    assert_eq!(manual["required_perm"], "approve");
    assert_eq!(manual["guards"][2]["reason"], "请确认已完成线下打款");
    let graph = ok(&["diagram", "-", "Withdrawal.status"], source);
    assert_eq!(graph.matches("-->").count(), 8);
    assert_eq!(graph.matches("candidate final").count(), 2);
    assert!(!graph.contains("RecordSecondConfirmation"));
}

const HEADER: &str = r#"pack flow @1
    enum State { "a", "b", "c" }
    component Job on node { state: State, owner: node, count: int }
    component Other on node { state: State }
"#;

#[test]
fn explicit_set_patch_and_inlined_member_use_the_bound_receiver() {
    let source = format!(
        "{HEADER}{}",
        r#"
        action Review(z: node, a: node, ok: bool) requires approve {
            guard ok and (z:Job.state == "a" or "b" == z:Job.state) else "denied"
            guard a:Job.state == "c"
            patch z:Job { state: "c" }
        }
        action Change() on Job requires write {
            guard self:Job.state == "c"
            set self:Job.state = "a"
        }
        action Caller(job: node) requires write { call job:Job.Change() }
        action Read(job: node) requires write {
            guard job:Job.state == "b"
            set job:Other.state = "c"
            patch job:Job { count: 1 }
        }
    "#
    );
    let report = facts(&source, "Job.state");
    let data = &report.doc["facts"];
    assert_eq!(data["transitions"].as_array().unwrap().len(), 3);
    assert_eq!(data["transitions"][0]["op"], "patch");
    assert_eq!(data["transitions"][0]["from"], "a");
    assert_eq!(data["transitions"][1]["from"], "b");
    assert_eq!(data["transitions"][2]["action"], "Caller");
    assert_eq!(data["transitions"][2]["entity"], "job");
    assert!(data["reads"]
        .as_array()
        .unwrap()
        .iter()
        .any(|r| r["path"] == "actions.Read.guards.0"));
    assert_eq!(data["entries"][0]["guards"][0]["reason"], "denied");
    assert_eq!(data["entries"][0]["guards"][0]["span"]["line"], 7);
    assert_eq!(data["unresolved"].as_array().unwrap().len(), 0);
}

#[test]
fn match_arms_keep_their_own_source_paths_without_claiming_unconditional_writes() {
    let source = format!(
        "{HEADER}{}",
        r#"
        action Review(job: node) requires write {
            match job:Job.state {
                .a => { check job:Job.state == .a set job:Job.state = .b },
                _ => {},
            }
        }
    "#
    );
    let report = facts(&source, "Job.state");
    let data = &report.doc["facts"];
    assert!(data["transitions"].as_array().unwrap().is_empty());
    assert_eq!(data["unresolved"][0]["reason"], "match_write");
    assert_eq!(
        data["unresolved"][0]["path"],
        "actions.Review.body.0.arms.0.1"
    );
    assert!(data["reads"].as_array().unwrap().iter().any(|site| {
        site["path"] == "actions.Review.body.0.arms.0.0.expr" && site["expr"].is_string()
    }));
}

#[test]
fn unknowns_never_become_edges() {
    let source = format!(
        "{HEADER}{}",
        r#"
        event Changed(job: node)
        action Dynamic(job: node, target: State) requires write {
            guard job:Job.state == "a"
            set job:Job.state = target
            emit Changed { job }
        }
        on Changed when event.job:Job.state == "a" { set event.job:Job.state = "b" }
        action OtherReceiver(x: node, y: node) requires write {
            guard x:Job.state == "a"
            set y:Job.state = "b"
        }
        action Mixed(x: node, ok: bool) requires write {
            guard x:Job.state == "a" or ok
            set x:Job.state = "b"
        }
        action Indirect(x: node) requires write { set x:Job.owner:Job.state = "b" }
        action Two(x: node) requires write {
            guard x:Job.state == "a"
            set x:Job.state = "b"
            set x:Job.state = "c"
        }
        action Late(x: node) requires write {
            set x:Job.state = "c"
            check x:Job.state == "c"
        }
        component Links on edge indexed {}
        action Many(x: node) requires write {
            for node in x -> Links scan 2 limit 1 { set node:Job.state = "b" }
        }
    "#
    );
    let report = facts(&source, "Job.state");
    let data = &report.doc["facts"];
    assert!(data["transitions"].as_array().unwrap().is_empty());
    let reasons: Vec<_> = data["unresolved"]
        .as_array()
        .unwrap()
        .iter()
        .map(|u| u["reason"].as_str().unwrap())
        .collect();
    assert_eq!(
        reasons,
        [
            "dynamic_target",
            "reaction_write",
            "no_same_binding_source",
            "partial_source_or",
            "indirect_receiver",
            "multiple_writes_possible_alias",
            "multiple_writes_possible_alias",
            "no_same_binding_source",
            "loop_write"
        ]
    );
    let graph = ok(&["diagram", "-", "Job.state"], &source);
    assert!(!graph.contains("-->"));
    assert!(graph.contains("Unresolved: Dynamic"));
}

#[test]
fn validates_before_analysis_and_rejects_bad_selectors() {
    for op in ["inspect", "diagram"] {
        let source = format!(
            "{HEADER}action Unused() on Job requires write {{ set self:Job.state = false }}"
        );
        let out = run(&[op, "-", "Job.missing"], &source);
        assert!(!out.status.success() && out.stdout.is_empty());
        assert!(String::from_utf8_lossy(&out.stderr).contains("-:5:"));
        for selector in ["Job", "Job.count", "Job.missing", "Missing.state"] {
            let out = run(&[op, "-", selector], HEADER);
            assert!(!out.status.success() && out.stdout.is_empty());
        }
        let out = run(
            &[op, "-", "Job.state"],
            &HEADER.replace("enum State", "open enum State"),
        );
        assert!(!out.status.success() && out.stdout.is_empty());
    }
}

#[test]
fn a_dependency_is_validated_but_not_silently_included_in_the_graph() {
    let source = r#"pack local @1
        use demo.withdrawal @1
        enum State { "x", "y" }
        component Withdrawal on node { status: State }
        action Change(x: node) requires write {
            guard x:Withdrawal.status == "x"
            set x:Withdrawal.status = "y"
        }
    "#;
    let missing = run(&["diagram", "-", "Withdrawal.status"], source);
    assert!(!missing.status.success() && missing.stdout.is_empty());
    let graph = ok(
        &[
            "diagram",
            "-",
            "Withdrawal.status",
            "--dep",
            concat!(
                env!("CARGO_MANIFEST_DIR"),
                "/../../../../docs/v2/examples/withdrawal.mw"
            ),
        ],
        source,
    );
    assert_eq!(graph.matches("-->").count(), 1);
    assert!(graph.contains("Change") && graph.contains("dependency_outside_scope"));
    assert!(!graph.contains("StartPayout"));
}

#[test]
fn mermaid_labels_cannot_inject_nodes_or_directives() {
    let source = r#"pack p @1
        enum State { "A\"] --> fake\n%%by", "end" }
        component Job on node { state: State }
    "#;
    let args = ["diagram", "-", "--field", "Job.state"];
    let graph = ok(&args, source);
    assert_eq!(graph, ok(&args, source));
    assert!(graph.starts_with("flowchart LR\n"));
    assert!(!graph.contains("-->") && !graph.contains("%%by"));
    assert!(graph.contains("#34;#93;"));
}
