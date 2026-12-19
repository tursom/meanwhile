use super::*;
use crate::mw::lexer::significant;

#[test]
fn preserves_member_order_and_positional_selectors() {
    let tokens = significant(
        "pack p @1 use a.b @2
         fn read(z: node, a: [edge?]) on C -> int {
             return f(a.b::get_value(z:C.n), event.x)
         }",
    )
    .unwrap();
    let parsed = parse(&tokens).unwrap();
    assert_eq!(
        parsed.header["requires"][0],
        json!({"id": "a.b", "version": 2})
    );
    let member = &parsed.members[0];
    assert_eq!(
        member.params,
        [
            ("z".into(), "ref(node)".into()),
            ("a".into(), "list(optional(ref(edge)))".into())
        ]
    );
    let Node::Expr(call) = &member.spec["expr"] else {
        panic!()
    };
    assert_eq!(call.args.len(), 2);
    assert_eq!(call.args[0].name, "a.b.get_value");
    assert_eq!(call.args[0].args.len(), 1);
    assert_eq!(call.args[0].args[0].kind, "field");
    assert_eq!(call.args[1].name, "event.x");
}

#[test]
fn recovery_discards_partial_marks_and_resumes_at_declarations() {
    let tokens = significant(
        "pack p @1
         component A on node { x: }
         component A on node { x: int }
         action Broken() requires write { check }
         enum Empty {}",
    )
    .unwrap();
    let first = parse(&tokens).err().unwrap();
    let errors = recover(&tokens);
    assert_eq!(first.span, errors[0].span);
    assert_eq!(
        errors.iter().map(|d| d.span.line).collect::<Vec<_>>(),
        [2, 4, 5]
    );
    assert_eq!(errors[2].message, "empty enum");
}

#[test]
fn functions_require_explicit_pure_returns_and_positional_calls() {
    for decl in [
        "predicate f() = true",
        "capability f = true",
        "property f on C -> bool { return true }",
        "fn f -> bool { return true }",
        "fn f() { return true }",
        "fn f() -> bool { check true }",
        "fn f() on C -> bool { return true emit E {} }",
        "fn f(self: node) -> node { return self }",
        "fn f() -> bool { return test(second: 2, first: 1) }",
        "fn f() -> bool { return dep::test(1, second: 2) }",
        "fn f(x:node) -> bool { return x:C.test(first: 1) }",
        "fn f() -> bool { return true } fn f() -> int { return 1 }",
        "fn abs(x:int) -> int { return x }",
    ] {
        let source = format!("pack p @1 {decl}");
        assert!(parse(&significant(&source).unwrap()).is_err(), "{decl}");
    }
    for ty in ["node", "edge", "ref"] {
        for signature in ["fn f()", "action A()"] {
            let source = format!("pack p @1 {signature} on {ty} requires write {{}}");
            let err = parse(&significant(&source).unwrap()).err().unwrap();
            assert!(err.message.contains("base type"));
        }
    }
}

#[test]
fn truncated_argument_lookahead_is_safe() {
    let tokens = significant("pack p @1 fn p() -> int { return f(x:a.b::C.value) }").unwrap();
    for end in 0..tokens.len() - 1 {
        let prefix = &tokens[..end];
        assert_eq!(parse(prefix).is_err(), !recover(prefix).is_empty());
    }
}

#[test]
fn both_recursive_and_iterative_expression_depth_are_bounded() {
    for expr in [
        format!("{}x", "not ".repeat(5000)),
        format!("{}x", "-".repeat(5000)),
        format!("x{}", "+x".repeat(5000)),
        format!("x{}", ":C.m()".repeat(5000)),
        format!("(x{}){}", ":C.x".repeat(60), ":C.x".repeat(60)),
    ] {
        let source = format!("pack p @1 fn p() -> int {{ return {expr} }}");
        let tokens = significant(&source).unwrap();
        assert_eq!(
            parse(&tokens).err().unwrap().message,
            "source nesting limit exceeded"
        );
    }
}

#[test]
fn nested_blocks_do_not_compound_expression_stack_depth() {
    let source = format!(
        "pack p @1 action A() requires write {{ {}check {}true{}",
        "step x:C.n to 1 using i limit 2 {".repeat(MAX_DEPTH - 1),
        "not ".repeat(MAX_DEPTH),
        "}".repeat(MAX_DEPTH)
    );
    parse(&significant(&source).unwrap()).unwrap();
}
