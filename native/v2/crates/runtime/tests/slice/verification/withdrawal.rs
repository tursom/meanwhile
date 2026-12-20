use super::*;
use meanwhile_blueprint::{mw, ActionStmt};
use ActionPerm::{Approve, SystemSync, Write};
use Value::{Int, Ref, Str};

const BUSINESS: &str = include_str!("../../../../../../../docs/v2/examples/withdrawal.mw");
const CHECKS: &str = include_str!("../../../../../../../docs/v2/examples/withdrawal_checks.mw");
const TOTAL: &str = "demo.withdrawal_checks.WalletTotal";
const WALLET: &str = "demo.withdrawal.Wallet";
const ORDER: &str = "demo.withdrawal.Withdrawal";
const SEED: &str = r#"pack demo.seed @1
use demo.withdrawal @1
node site {
    demo.withdrawal::WithdrawalSettings { consumerEnabled: true, businessEnabled: true }
    demo.withdrawal::FeePolicy { deductFromAmount: true, roundingOffset: 50 }
}
node shop {
    demo.withdrawal::Merchant { platform: site }
    demo.withdrawal::WithdrawalSettings { consumerEnabled: true, businessEnabled: true }
}
node reviewer { demo.withdrawal::Reviewer { merchant: shop } }
node owner { demo.withdrawal::VerifiedIdentity { name: "Alice" } }
node wallet {
    demo.withdrawal::Wallet { owner, merchant: shop, accountType: "consumer", availableCents: 30000, frozenCents: 0 }
}"#;

pub(super) fn compile(fault: Option<&str>) -> Result<Arc<CompiledPackSet>, String> {
    let mut docs = [BUSINESS, CHECKS, SEED]
        .into_iter()
        .map(|s| mw::parse(s).map_err(|e| e.to_string()))
        .collect::<Result<Vec<_>, _>>()?;
    if let Some(source) = fault {
        let doc = mw::parse(source).map_err(|e| e.to_string())?;
        let pack = doc.blueprint()?;
        // Mutants can corrupt committed data, not change the state identity
        // assumptions (e.g. delete/recreate, draw randomness or suspend).
        if !pack.actions.is_empty()
            || !pack.components.is_empty()
            || !pack.views.is_empty()
            || pack.reactions.iter().flat_map(|r| &r.body).any(|stmt| {
                !matches!(
                    stmt,
                    ActionStmt::Let { .. } | ActionStmt::SetField { .. } | ActionStmt::Patch { .. }
                )
            })
        {
            return Err("expected a data-only reaction fault pack".into());
        }
        docs.push(doc);
    }
    meanwhile_compiler::compile_mw(&docs).map_err(|(i, e)| format!("{}: {e}", docs[i].id()))
}

pub(super) fn validate_domains(spec: &Spec) -> Result<(), String> {
    for rule in &spec.rules {
        if !rule.view.starts_with("demo.withdrawal_checks.") {
            return Err(format!("not a check view: {}", rule.view));
        }
        let expected = if rule.view == TOTAL { WALLET } else { ORDER };
        if rule.bind.values().next().unwrap() != expected {
            return Err(format!("{}: expected domain {expected}", rule.id));
        }
    }
    Ok(())
}

fn node_ref(name: &str) -> EntityRef {
    EntityRef::Persistent {
        scope: search::scope(),
        id: EntityId::Node(NodeId(name.into())),
    }
}
fn node(name: &str) -> Value {
    Ref(node_ref(name))
}
fn text(s: &str) -> Value {
    Str(s.into())
}
fn call<const N: usize>(action: &str, args: [(&str, Value); N]) -> CommandCall {
    CommandCall {
        scope: search::scope(),
        action: format!("demo.withdrawal.{action}"),
        args: args.into_iter().map(|(k, v)| (k.into(), v)).collect(),
    }
}

// Domain restrictions are reference availability and fresh IDs, NOT status guards.
pub(super) fn candidates(graph: &Graph) -> Vec<Step> {
    if !graph.contains_key(&node_ref("order")) {
        return [199, 10000]
            .map(|amount| {
                (
                    Write,
                    call(
                        "SubmitWithdrawal",
                        [
                            ("orderId", text("order")),
                            ("applicant", node("owner")),
                            ("account", node("wallet")),
                            ("payoutAccount", text("test")),
                            ("name", text("Alice")),
                            ("amountCents", Int(amount)),
                        ],
                    ),
                )
            })
            .into();
    }
    let order = ("order", node("order"));
    let operator = ("operator", node("reviewer"));
    let mut steps = vec![(
        Approve,
        call(
            "RejectWithdrawal",
            [operator.clone(), order.clone(), ("reason", text("review"))],
        ),
    )];
    for round in [0, 1] {
        steps.push((
            SystemSync,
            call(
                "RecordSecondConfirmation",
                [
                    operator.clone(),
                    order.clone(),
                    ("channel", text("wechat")),
                    ("round", Int(round)),
                    ("proofId", text("proof")),
                ],
            ),
        ));
    }
    for reference in ["wire", ""] {
        steps.push((
            Approve,
            call(
                "ConfirmOfflinePayment",
                [
                    operator.clone(),
                    order.clone(),
                    ("channel", text("wechat")),
                    ("transferId", text(reference)),
                    ("proofId", text("proof")),
                ],
            ),
        ));
    }
    if graph.contains_key(&node_ref("attempt")) {
        for (action, amount, detail) in [
            ("RecordPayoutFailure", 9900, ("reason", text("declined"))),
            ("RecordPayoutSuccess", 9899, ("transferId", text("ok"))),
            ("RecordPayoutSuccess", 9900, ("transferId", text("ok"))),
        ] {
            steps.push((
                SystemSync,
                call(
                    action,
                    [
                        order.clone(),
                        ("attempt", node("attempt")),
                        ("actualChannel", text("alipay")),
                        ("amountCents", Int(amount)),
                        detail,
                    ],
                ),
            ));
        }
    } else {
        steps.push((
            Approve,
            call(
                "StartPayout",
                [
                    operator,
                    order,
                    ("attemptId", text("attempt")),
                    ("channel", text("alipay")),
                ],
            ),
        ));
    }
    steps
}

// A bad receipt need not be observable in either the proof or the attempt.
pub(super) fn check_receipt(step: &Step) -> Result<(), String> {
    if step.1.action == "demo.withdrawal.RecordPayoutSuccess"
        && step.1.args["amountCents"] != Int(9900)
    {
        return Err(format!("accepted wrong receipt: {step:?}"));
    }
    Ok(())
}

// Independent oracle only. A disagreement never manufactures a MW rule hit.
pub(super) fn cross_check(
    world: &World,
    graph: &Graph,
    spec: &Spec,
    findings: &[Finding],
) -> Result<(), String> {
    if !spec.rules.iter().any(|r| r.view == TOTAL) {
        return Ok(());
    }
    let ids = &world.plan.comp_by_name;
    let mut total = 0i64;
    for components in graph.values() {
        if let Some(Value::Map(order)) = components.get(&ids[ORDER]) {
            if order["account"] != node("wallet") {
                return Err("unexpected wallet".into());
            }
            if let Some(Value::Map(hold)) = components.get(&ids["demo.withdrawal.FundsHold"]) {
                let Int(amount) = hold["remainingCents"] else {
                    return Err("invalid hold".into());
                };
                total = total.checked_add(amount).ok_or("hold sum overflow")?;
            }
        }
    }
    let Value::Map(wallet) = &graph[&node_ref("wallet")][&ids[WALLET]] else {
        return Err("missing wallet".into());
    };
    let actual = &wallet["frozenCents"];
    let rows: Vec<_> = findings.iter().filter(|f| f.view == TOTAL).collect();
    match rows.as_slice() {
        [] if *actual == Int(total) => Ok(()),
        [row]
            if *actual != Int(total)
                && row.details.get("expected") == Some(&Int(total))
                && row.details.get("actual") == Some(actual) =>
        {
            Ok(())
        }
        _ => Err(format!(
            "WalletTotal disagrees with Rust: expected {total}, actual {actual:?}, MW {rows:?}"
        )),
    }
}

// A separate trace, not an expansion of the single-ID BFS input domain.
#[test]
fn wallet_total_includes_both_orders_after_payment() {
    let plan = compile(Some(include_str!(
        "../../../../../../../docs/v2/examples/verification/mutations/residual_fee.mw"
    )))
    .unwrap();
    let first = candidates(&Graph::new()).pop().unwrap();
    let mut second = first.clone();
    second.1.args.insert("orderId".into(), text("other"));
    let world = World::replay(&plan, Some(&seed()), &[first, second]).unwrap();
    let totals = || {
        world
            .rows(TOTAL, [("account".into(), node("wallet"))].into())
            .unwrap()
    };
    assert!(totals().is_empty());
    let payment = candidates(&world.state().unwrap().graph)
        .into_iter()
        .find(|(_, command)| command.action == "demo.withdrawal.ConfirmOfflinePayment")
        .unwrap();
    assert!(world.execute(&payment).unwrap());
    let rows = totals();
    let [Value::Map(row)] = rows.as_slice() else {
        panic!("expected one wallet diagnostic: {rows:?}");
    };
    assert_eq!(row["expected"], Int(10100));
    assert_eq!(row["actual"], Int(10000));
}
