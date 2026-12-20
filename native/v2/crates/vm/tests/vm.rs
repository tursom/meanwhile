#![forbid(unsafe_code)]

mod common;
use common::{plan, run, Context};
use meanwhile_blueprint::{ExprOp::*, Reg, SlotRef::*};
use meanwhile_model::{BudgetLimit, BudgetMeter, CompTypeId, ErrorCode, KernelError, Value::*};
use meanwhile_vm::{EvalContext, ScalarVm};

const A: Reg = Reg(0);
const B: Reg = Reg(1);
const C: Reg = Reg(63);
const COMP: CompTypeId = CompTypeId(9);

fn meter(max_vm_ops: u64) -> BudgetMeter {
    BudgetMeter::new(BudgetLimit {
        max_vm_ops,
        ..Default::default()
    })
}

#[test]
fn and_or_skip_division_and_context_reads_and_pay_only_for_the_taken_path() {
    for (condition, branch) in [(false, JumpIfFalse(A, 6)), (true, JumpIfTrue(A, 6))] {
        let ctx = Context::default();
        let mut budget = meter(3);
        let mut p = plan(vec![
            LoadConst(A, Bool(condition)),
            branch,
            LoadSlot(B, CurrentNode),
            HasComp(C, B, COMP),
            LoadConst(B, Int(0)),
            Div(A, B, B),
            Return(A),
        ]);
        p.max_ops = 3;
        assert_eq!(ScalarVm::eval(&p, &ctx, &mut budget), Ok(Bool(condition)));
        assert_eq!(budget.vm_ops, 3);
        assert_eq!(ctx.reads.get(), 0);
    }
}

#[test]
fn choose_uses_absolute_targets_and_skips_the_other_arm() {
    for (condition, expected) in [(true, 10), (false, 11)] {
        let ops = vec![
            LoadConst(A, Bool(condition)),
            JumpIfFalse(A, 4),
            LoadConst(C, Int(10)),
            Jump(5),
            LoadConst(C, Int(11)),
            Return(C),
        ];
        assert_eq!(run(ops), Ok(Int(expected)));
    }
    assert_eq!(
        run(vec![
            LoadConst(A, Bool(true)),
            JumpIfFalse(A, 4),
            LoadConst(B, Int(7)),
            Jump(6),
            LoadConst(C, Int(0)),
            Div(B, C, C),
            Return(B)
        ]),
        Ok(Int(7))
    );
}

#[test]
fn shared_and_local_budgets_stop_before_the_disallowed_operation() {
    let ctx = Context::default();
    let mut p = plan(vec![
        LoadSlot(A, CurrentEdge),
        GetField(A, A, COMP, 1),
        Return(A),
    ]);
    for (limit, plan_limit) in [(1, 3), (3, 1), (0, 3), (3, 0)] {
        p.max_ops = plan_limit;
        let mut budget = meter(limit);
        let err = ScalarVm::eval(&p, &ctx, &mut budget).unwrap_err();
        assert_eq!(err.code, ErrorCode::BudgetExceeded);
        assert_eq!(budget.vm_ops, limit.min(plan_limit.into()));
        assert_eq!(ctx.reads.get(), 0);
    }
    p.max_ops = 3;
    let mut budget = meter(5);
    assert_eq!(ScalarVm::eval(&p, &ctx, &mut budget), Ok(Int(22)));
    assert_eq!(
        ScalarVm::eval(&p, &ctx, &mut budget).unwrap_err().code,
        ErrorCode::BudgetExceeded
    );
    assert_eq!(budget.vm_ops, 5);
    assert_eq!(ctx.reads.get(), 2);
}

#[test]
fn slots_and_component_access_use_the_context_and_field_table() {
    let ctx = Context::default();
    for (source, expected) in [
        (SelfEntity, Ref(ctx.current_node().unwrap())),
        (CurrentNode, Ref(ctx.current_node().unwrap())),
        (CurrentEdge, Ref(ctx.current_edge().unwrap())),
        (Param(300), Int(13)),
        (Local(255), Int(12)),
        (EventField(300), Int(14)),
        (Accumulator, Int(15)),
        (Param(42), Null),
        (EventField(42), Null),
    ] {
        assert_eq!(run(vec![LoadSlot(C, source), Return(C)]), Ok(expected));
    }
    assert_eq!(
        run(vec![
            LoadSlot(A, SelfEntity),
            HasComp(A, A, COMP),
            Return(A)
        ]),
        Ok(Bool(true))
    );
    assert_eq!(
        run(vec![
            LoadSlot(A, CurrentEdge),
            HasComp(A, A, COMP),
            Return(A)
        ]),
        Ok(Bool(false))
    );
    assert_eq!(
        run(vec![
            LoadSlot(A, CurrentEdge),
            GetField(A, A, COMP, 1),
            Return(A)
        ]),
        Ok(Int(22))
    );
    assert_eq!(
        run(vec![
            LoadSlot(A, CurrentEdge),
            GetField(A, A, COMP, 0),
            Return(A)
        ]),
        Err(KernelError::new(ErrorCode::NotFound, "unavailable"))
    );
}

#[test]
fn contexts_without_graph_access_deny_relation_reads() {
    for op in [EdgeSource(B, A), EdgeTarget(B, A)] {
        let err = run(vec![LoadSlot(A, CurrentEdge), op, Return(B)]).unwrap_err();
        assert_eq!(err.code, ErrorCode::Unauthorized);
    }
    let err = run(vec![
        LoadSlot(A, CurrentNode),
        EdgeExists(B, A, A, COMP, 4),
        LoadConst(B, Bool(true)),
        Return(B),
        Not(B, B),
        Return(B),
    ])
    .unwrap_err();
    assert_eq!(err.code, ErrorCode::Unauthorized);
}

#[test]
fn collection_rejects_invalid_blocks_and_unavailable_sources() {
    use meanwhile_blueprint::AggregateKind;
    for (project, resume, expected) in [
        (3, 3, ErrorCode::Unauthorized),
        (1, 3, ErrorCode::SchemaInvalid),
        (4, 3, ErrorCode::SchemaInvalid),
        (3, 4, ErrorCode::SchemaInvalid),
    ] {
        let err = run(vec![
            Collect {
                dst: A,
                source: None,
                component: COMP,
                reducer: AggregateKind::Count,
                initial: Int(0),
                project,
                resume,
            },
            LoadConst(A, Bool(true)),
            Return(A),
            Return(A),
        ])
        .unwrap_err();
        assert_eq!(err.code, expected);
    }
}

#[test]
fn malformed_plans_fail_without_panics_or_loops() {
    for ops in [
        vec![],
        vec![LoadConst(A, Null)],
        vec![Return(A)],
        vec![Return(Reg(255))],
        vec![LoadConst(Reg(64), Null), Return(A)],
        vec![Not(A, B), Return(A)],
        vec![LoadConst(A, Int(1)), Not(B, A), Return(B)],
        vec![LoadSlot(A, CurrentEdge), GetField(B, A, COMP, 2), Return(B)],
        vec![LoadConst(A, Null), HasComp(B, A, COMP), Return(B)],
        vec![Jump(0)],
        vec![Jump(1)],
        vec![Jump(u16::MAX)],
        vec![
            LoadSlot(A, CurrentNode),
            EdgeExists(B, A, A, COMP, 2),
            Return(B),
        ],
        vec![LoadConst(A, Bool(false)), JumpIfTrue(A, 0), Return(A)],
        vec![LoadConst(A, Bool(true)), JumpIfFalse(A, 1), Return(A)],
        vec![LoadConst(A, Int(0)), JumpIfFalse(A, 2), Return(A)],
    ] {
        assert_eq!(run(ops).unwrap_err().code, ErrorCode::SchemaInvalid);
    }
}

#[test]
fn half_open_interval_and_boolean_negation() {
    for x in [0, 1, 2, 3] {
        let ops = vec![
            LoadConst(A, Int(x)),
            LoadConst(B, Int(1)),
            Ge(C, A, B),
            JumpIfFalse(C, 6),
            LoadConst(B, Int(3)),
            Lt(C, A, B),
            Not(C, C),
            Return(C),
        ];
        assert_eq!(run(ops), Ok(Bool(!(1..3).contains(&x))));
    }
}
