// Exercise the same native engine as tools/mw_verify.py without invoking Python.
#[path = "verification/mod.rs"]
mod verification;

use meanwhile_model::Value::Int;
use verification::{run, Goal, Report, Rule, Spec};

const RESIDUAL: &str =
    include_str!("../../../../../../docs/v2/examples/verification/mutations/residual_fee.mw");
const ATTEMPT: &str = include_str!(
    "../../../../../../docs/v2/examples/verification/mutations/incorrect_attempt_amount.mw"
);

fn spec() -> Spec {
    let rules = [
        "MissingHold",
        "WrongHold",
        "PaidWithoutProof",
        "ProofBeforePayment",
        "InvalidProof",
        "WalletTotal",
    ]
    .map(|id| {
        let (param, domain) = if id == "WalletTotal" {
            ("account", "Wallet")
        } else {
            ("order", "Withdrawal")
        };
        Rule {
            id: id.into(),
            view: format!("demo.withdrawal_checks.{id}"),
            bind: [(param.into(), format!("demo.withdrawal.{domain}"))].into(),
            expect: "empty".into(),
            severity: "error".into(),
        }
    });
    Spec {
        max_states: 128,
        rules: rules.into(),
        reachability: vec![Goal {
            component: "demo.withdrawal.Withdrawal".into(),
            field: "status".into(),
            values: ["pending", "processing", "failed", "paid", "rejected"]
                .map(String::from)
                .into(),
        }],
    }
}

#[test]
fn finite_withdrawal_graph() {
    let r = run(&spec(), None).unwrap();
    assert_eq!(r.status, "PASS", "{r:?}");
    assert!(r.complete && r.findings.is_empty());
    assert_eq!(
        (r.states, r.checked, r.committed, r.rejected),
        (19, 19, 21, 111)
    );
    assert_eq!(r.reached.len(), 5);
    assert_eq!(r.bindings["WalletTotal"], 19);
    assert_eq!(r.bindings["WrongHold"], 18);
    println!(
        "{} states, {} committed, {} rejected",
        r.states, r.committed, r.rejected
    );
}

fn replay(fault: &str, actions: &[&str]) -> Report {
    let report = run(&spec(), Some(fault)).unwrap();
    assert_eq!(report.status, "FAIL", "{report:?}");
    assert!(report.replayed);
    assert_eq!(
        report
            .path
            .iter()
            .map(|(_, c)| c.action.as_str())
            .collect::<Vec<_>>(),
        actions
    );
    report
}

#[test]
fn replay_incorrect_attempt_amount() {
    let r = replay(
        ATTEMPT,
        &[
            "demo.withdrawal.SubmitWithdrawal",
            "demo.withdrawal.StartPayout",
            "demo.withdrawal.RecordPayoutSuccess",
        ],
    );
    assert_eq!(r.findings.len(), 1);
    let finding = &r.findings[0];
    assert_eq!(finding.rule_id, "InvalidProof");
    assert_eq!(finding.details["expected"], Int(9900));
    assert_eq!(finding.details["actual"], Int(9899));
}

#[test]
fn replay_residual_fee() {
    let r = replay(
        RESIDUAL,
        &[
            "demo.withdrawal.SubmitWithdrawal",
            "demo.withdrawal.ConfirmOfflinePayment",
        ],
    );
    assert_eq!(
        r.findings
            .iter()
            .map(|f| f.rule_id.as_str())
            .collect::<Vec<_>>(),
        ["WrongHold", "WalletTotal"]
    );
    assert_eq!(r.findings[1].details["expected"], Int(100));
    assert_eq!(r.findings[1].details["actual"], Int(0));
}
