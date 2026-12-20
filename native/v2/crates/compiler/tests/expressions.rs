#![forbid(unsafe_code)]

use meanwhile_blueprint::*;
use meanwhile_compiler::compile_pack_set;
use meanwhile_model::{ErrorCode, KernelError, Value};

fn expression(source: &str) -> Result<ExprPlan, KernelError> {
    let mut doc = BlueprintDoc::from_yaml(
        "format: meanwhile.blueprint/2
pack: {id: p, version: 1}
components:
  C: {target: node, fields: {n: {type: int}, s: {type: str}}}
predicates:
  P:
    params: {z: str, n: int, b: bool, a: 'optional(int)', d: decimal, r: rational, l: 'list(str)'}
    expr: 'false'",
    )
    .unwrap();
    doc.predicates.get_mut("P").unwrap().expr = source.into();
    let compiled = compile_pack_set(&[doc]).map_err(|mut errors| errors.remove(0))?;
    Ok(compiled.expr_plans[0].clone())
}

#[test]
fn type_domains_optional_promotion_and_pure_builtins() {
    for source in [
        "abs(-n) + 2 * (n - 5) / 3 % 2",
        "-9223372036854775808",
        "not b or false and true",
        "clamp(d,decimal('0.0'),decimal('1.00'))",
        "r * rational('12/35')",
        "coalesce(a, 1) + n",
        "min_non_null(a, null, n) >= n",
        "max_non_null(a, a) == null",
        "len(merge_rank_rrf(l,l))",
        "contains(z,'λ')",
        "contains(l,z)",
        "starts_with(z, 'x')",
        "'s' + 'z'",
        "z + ' ' + str(n + 1) + str(b) + str(z) + str(d) + str(r) + str(1.25)",
        "str(coalesce(a, 0)) + choose(b, 'a', 'b')",
        "has(node, C) and get(node,p.C.n) > 0",
        "get(node,C.s) != 'x'",
        "self == node",
        "choose(b, n, null) == a",
        "choose(b, 'a', 'b') < z",
        "acc + 1",
        "1.2 + 2e2 - 3.4E-2 * float(n)",
        "clamp(1.0, -1e+3, 1.5)",
    ] {
        expression(source).unwrap_or_else(|e| panic!("{source}: {e}"));
    }
    for source in [
        "",
        "a+1",
        "d + n",
        "d < r",
        "1 == true",
        "1.2 + 1",
        "2e2 == d",
        "float(1.0)",
        "1e999",
        "1e-",
        "1.",
        "-9223372036854775809",
        "9223372036854775808",
        "rational('1/0')",
        "decimal('inf')",
        "choose(1, true, false)",
        "choose(b, r, 1)",
        "1<2<3",
        "not 0",
        "1 and true",
        "b or 0",
        "n / r",
        "z + n",
        "1 + 'x'",
        "z - 'x'",
        "z + choose(b, 'x', null)",
        "str()",
        "str(n, b)",
        "str(null)",
        "str(a)",
        "str(l)",
        "str(node)",
        "abs('z')",
        "contains(l, n)",
        "clamp(1,2)",
        "len(3)",
        "coalesce()",
        "min_non_null(a,d)",
        "has(edge,C)",
        "get(node,C.bad)",
        "get(n,C.n)",
        "get(node,C)",
        "get(node,foreign.C.n)",
        "'unterminated",
        "no_such_slot",
        "3 4",
        "patch(node,C)",
        "event.x",
        "checkpoint",
    ] {
        let err = expression(source).expect_err(source);
        assert_eq!(err.span.unwrap().rule, "predicates.P.expr", "{source}");
    }
}

#[test]
fn collection_lowering_tracks_sources_blocks_types_and_inline_boundaries() {
    let source = r#"pack demo @1
        component Lot on node { qty: int }
        component Link on edge {}
        fn available() -> bool { return exists lot has Lot }
        fn lookup() -> int? { return min lot has Lot { lot:Lot.qty } }
        view Totals() { project { total: sum lot has Lot where lot:Lot.qty > 0 { lot:Lot.qty } } }
    "#;
    let compile = |s: &str| meanwhile_compiler::compile_mw(&[mw::parse(s).unwrap()]);
    let plan = compile(source).unwrap();
    let lot = plan.comp_by_name["demo.Lot"];
    let sum = plan
        .expr_plans
        .iter()
        .find(|expr| {
            matches!(expr.ops[0],
        ExprOp::Collect { component, reducer: AggregateKind::Sum, .. } if component == lot)
        })
        .unwrap();
    assert!(sum
        .ops
        .iter()
        .any(|op| matches!(op, ExprOp::LoadSlot(_, SlotRef::CollectionItem))));
    assert_eq!(sum.max_ops as usize, sum.ops.len());
    assert_eq!(
        plan.pack_digest,
        compile(&source.replace("lot", "batch"))
            .unwrap()
            .pack_digest
    );
    assert_ne!(
        plan.pack_digest,
        compile(&source.replace("> 0", "> 1")).unwrap().pack_digest
    );
    for (from, to) in [
        ("-> int?", "-> int"),
        ("exists lot has Lot", "exists lot has Link"),
        (
            "available() -> bool { return exists lot has Lot",
            "available(seed: node) -> bool { return exists lot in seed -> Link",
        ),
        ("sum lot", "forall lot"),
        ("where lot:Lot.qty > 0", "where 42"),
        ("where lot:Lot.qty > 0", "where available()"),
        ("{ lot:Lot.qty }", "{ true }"),
    ] {
        let bad = source.replace(from, to);
        compile(&bad).expect_err(&bad);
    }
    let index =
        format!("{source}\nindex visible on Lot where available() order by (qty, entity_id)");
    let (_, diagnostic) = compile(&index).unwrap_err();
    assert!(diagnostic.message.contains("index filters"), "{diagnostic}");
}

#[test]
fn local_str_function_keeps_its_original_meaning() {
    let doc = mw::parse(
        "pack demo @1
         fn str(n: int) -> int { return n + 1 }
         fn next(n: int) -> int { return str(n) + 1 }",
    )
    .unwrap();
    meanwhile_compiler::compile_mw(&[doc]).unwrap();
}

#[test]
fn short_circuit_skips_dead_division_and_budget_is_longest_forward_path() {
    use ExprOp::*;
    let plan = expression("choose(false, 1/0, 7)").unwrap();
    assert!(matches!(
        plan.ops.as_slice(),
        [
            LoadConst(Reg(0), Value::Bool(false)),
            JumpIfFalse(Reg(0), 6),
            LoadConst(Reg(0), _),
            LoadConst(Reg(1), _),
            Div(Reg(0), Reg(0), Reg(1)),
            Jump(7),
            LoadConst(Reg(0), Value::Int(7)),
            Return(Reg(0))
        ]
    ));
    assert_eq!(plan.max_ops, 7);
    for (prefix, truth) in [("true or", true), ("false and", false)] {
        let plan = expression(&format!("{prefix} 1 / 0 == 2")).unwrap();
        let target = match plan.ops[1] {
            JumpIfTrue(Reg(0), t) if truth => t,
            JumpIfFalse(Reg(0), t) if !truth => t,
            _ => panic!(),
        };
        assert!(matches!(plan.ops[target as usize], Return(Reg(0))));
    }
    for depth in 1..10 {
        let mut src = "b".to_owned();
        for _ in 0..depth {
            src = format!("choose(b, b and ({src}), false or b)");
        }
        let p = expression(&src).unwrap();
        let mut reach = vec![1u32; p.ops.len()];
        for (i, op) in p.ops.iter().enumerate() {
            if let Jump(t) | JumpIfTrue(_, t) | JumpIfFalse(_, t) = op {
                assert!(i < *t as usize && (*t as usize) < p.ops.len());
                reach[*t as usize] = reach[*t as usize].max(reach[i] + 1);
            }
            if !matches!(op, Jump(_) | Return(_)) {
                reach[i + 1] = reach[i + 1].max(reach[i] + 1);
            }
        }
        assert_eq!(p.max_ops, *reach.last().unwrap());
    }
}

#[test]
fn bounded_register_stack_and_parse_depth() {
    let args = |n| format!("coalesce({})", vec!["n"; n].join(","));
    assert!(matches!(
        expression(&args(64)).unwrap().ops[63],
        ExprOp::LoadSlot(Reg(63), _)
    ));
    assert_eq!(
        expression(&args(65)).unwrap_err().code,
        ErrorCode::BudgetExceeded
    );
    let long = vec!["1"; 512].join("+");
    assert_eq!(expression(&long).unwrap().max_ops, 1024);
    let nested = format!("{}1{}", "abs(".repeat(500), ")".repeat(500));
    assert_eq!(
        expression(&nested).unwrap_err().code,
        ErrorCode::BudgetExceeded
    );
    assert_eq!(
        expression(&vec!["1"; 32768].join("+")).unwrap_err().code,
        ErrorCode::BudgetExceeded
    );
}

#[test]
fn exact_literals_strings_and_lexical_parameter_slots() {
    use ExprOp::LoadConst;
    assert!(
        matches!(&expression("'a\\'b\\n'").unwrap().ops[0],LoadConst(_,Value::Str(s)) if s=="a'b\n")
    );
    assert!(
        matches!(&expression("rational('4/6')").unwrap().ops[0],LoadConst(_,Value::Rational(r)) if r.to_string()=="2/3")
    );
    assert!(
        matches!(&expression("decimal('1.2500')").unwrap().ops[0],LoadConst(_,Value::Decimal(d)) if d.scale == -2)
    );
    assert!(matches!(
        &expression("z").unwrap().ops[0],
        ExprOp::LoadSlot(_, SlotRef::Param(6))
    ));
}

#[test]
fn inlining_depth_and_statement_depth_are_bounded_before_expansion() {
    let mut doc = BlueprintDoc::from_yaml("format: meanwhile.blueprint/2\npack: {id: p, version: 1}\nactions:\n  A: {required_perm: write, body: []}").unwrap();
    // Build from the leaf so each intermediate chain can be compiled.
    for n in (0..100).rev() {
        doc.predicates.insert(
            format!("p{n}"),
            Predicate {
                params: Params::new(),
                expr: if n == 99 {
                    "true".into()
                } else {
                    format!("p{}()", n + 1)
                },
            },
        );
        match 99 - n {
            64 => {
                compile_pack_set(std::slice::from_ref(&doc)).unwrap();
            }
            65 => assert_eq!(
                compile_pack_set(std::slice::from_ref(&doc)).unwrap_err()[0].code,
                ErrorCode::BudgetExceeded
            ),
            _ => {}
        }
    }
    assert_eq!(
        compile_pack_set(std::slice::from_ref(&doc)).unwrap_err()[0].code,
        ErrorCode::BudgetExceeded
    );
    doc.predicates.clear();
    let mut body = vec![];
    for _ in 0..100 {
        body = vec![ActionStmt::StepLoop {
            clock: "node".into(),
            target: "0".into(),
            component: "C".into(),
            field: "f".into(),
            index: "I".into(),
            max_steps: Some(1),
            hook: None,
            body,
        }];
    }
    doc.actions.get_mut("A").unwrap().body = body;
    assert_eq!(
        compile_pack_set(&[doc]).unwrap_err()[0].code,
        ErrorCode::BudgetExceeded
    );
}
