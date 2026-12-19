use crate::mw::{check_calls, parse, Document};
use serde_json::json;

#[test]
fn forward_members_keep_positional_order_and_inline_at_the_use_site() {
    let doc = parse(
        "pack p @1
         action Run(x:node) requires write { call x:C.Put(9, 3) }
         action Put(z:int, a:int) on C requires write {
             guard self:C.sub(z, a) > 0
             set self:C.n = z - a
         }
         fn sub(z:int, a:int) on C -> int { return z - a }
         component C on node { n:int }",
    )
    .unwrap();
    assert_eq!(
        doc.doc["predicates"]["__mw_1_C_sub"]["expr"],
        "__mw_result__mw_1_C_sub(p00001 - p00002)"
    );
    assert_eq!(
        doc.doc["actions"]["Run"]["body"],
        json!([
            {"op":"guard", "expr":"__mw_1_C_Put(x, 9, 3)"},
            {"op":"guard", "expr":"__mw_1_C_sub(x, 9, 3) > 0"},
            {"op":"set_field", "target":"x", "component":"C", "field":"n", "value":"9 - 3"}
        ])
    );
    assert!(doc.validation_actions.is_empty());
    assert_eq!(doc.locate("actions.Run.body.0").line, 2);
    assert_eq!(doc.locate("actions.Run.body.1.expr").line, 4);
    assert_eq!(doc.locate("actions.Run.body.2.value").line, 5);
}

#[test]
fn ordinary_and_component_functions_share_ordered_slots_and_result_checks() {
    let doc = parse(
        "pack p @1
         fn ok(z: node, a: node) -> bool {
             return z has C and z:C.owns(a) and owns(z, a)
         }
         fn owns(item: node) on C -> bool { return owns(self, item) }
         fn owns(z: node, a: node) -> bool { return z:C.item == a }
         component C on node { item:node }
         fn count() -> int { return 7 }",
    )
    .unwrap();
    let predicates = &doc.doc["predicates"];
    assert_eq!(
        predicates["ok"],
        json!({
            "params": {"p00000": "ref(node)", "p00001": "ref(node)"},
            "expr": "__mw_resultok(has(p00000, C) and __mw_1_C_owns(p00000, p00001) and owns(p00000, p00001))"
        })
    );
    assert_eq!(
        predicates["owns"]["expr"],
        "__mw_resultowns(get(p00000, C.item) == p00001)"
    );
    assert_eq!(
        predicates["__mw_1_C_owns"]["expr"],
        "__mw_result__mw_1_C_owns(owns(p00000, p00001))"
    );
    assert_eq!(predicates["__mw_resultowns"]["params"]["value"], "bool");
    assert_eq!(
        predicates["count"],
        json!({"params": {}, "expr": "__mw_resultcount(7)"})
    );
    assert_eq!(
        predicates["__mw_resultcount"],
        json!({"params": {"value":"int"}, "expr":"value"})
    );
    assert_eq!(doc.locate("predicates.ok.expr").line, 3);
    doc.blueprint().unwrap();
}

#[test]
fn qualified_calls_require_unambiguous_parameter_order() {
    let source = "pack p @1 use demo.base @1\nfn n() -> int { return demo.base::sub(9, 3) }";
    let user = parse(source).unwrap();
    let base = parse("pack demo.base @1 fn sub(z:int, a:int) -> int { return z - a }").unwrap();
    assert_eq!(
        user.doc["predicates"]["n"]["expr"],
        "__mw_resultn(demo.base.sub(9, 3))"
    );
    assert_eq!(
        base.doc["predicates"]["sub"]["expr"],
        "__mw_resultsub(p00000 - p00001)"
    );
    let wrong = parse(&source.replace("9, 3", "9")).unwrap();
    let docs = [base, user];
    check_calls(&docs).unwrap();
    let [base, user] = docs;
    let (index, error) = check_calls(&[base, wrong]).unwrap_err();
    assert_eq!((index, error.span.line), (1, 2));
    assert!(error.message.contains("expects 2"));
    let yaml = Document::from_source(
        "pack: {id: demo.base, version: 1}\npredicates: {sub: {params: {z: int, a: int}, expr: 'z - a'}}",
        "yaml",
    ).unwrap();
    assert!(check_calls(&[yaml, user])
        .unwrap_err()
        .1
        .message
        .contains("parameter order"));
}

#[test]
fn function_calls_never_fall_back_to_another_namespace() {
    let base = "pack p @1 component C on node { n:int }
                fn n(x:node) -> int { return x:C.n }
                fn value() on C -> int { return self:C.n }";
    for (body, error) in [
        ("self:C.n", "self"),
        ("n()", "expects 1"),
        ("value()", "unknown local function"),
        ("x:C.value", "require ()"),
        ("x:C.n()", "unknown member"),
        ("choose(true, 1, 2)", "match { ok => a, _ => b }"),
    ] {
        let source = format!("{base} fn test(x:node) -> int {{ return {body} }}");
        assert!(
            parse(&source).unwrap_err().message.contains(error),
            "{body}"
        );
    }
}

#[test]
fn only_a_value_match_subject_can_prove_an_initial_receiver_read() {
    use crate::mw::{lexer, parser};
    let tokens = lexer::significant(
        "pack p @1
         fn a() on C -> int { return match self:C.n { _ => 1 } }
         fn b() on C -> int { return match { true => 1, _ => self:C.n } }",
    )
    .unwrap();
    let parsed = parser::parse(&tokens).unwrap();
    for (m, expected) in parsed.members.iter().zip([true, false]) {
        let expr = super::expression(&m.spec["expr"]);
        assert_eq!(super::first_read(expr, "C", &json!({"n": {}})), expected);
    }
}

#[test]
fn validation_only_actions_do_not_overwrite_public_actions() {
    let doc = parse(
        "pack p @1 component C on edge {}
         action __mw_1_C_A() requires read {}
         action A(z:int, a:str) on C requires write { check dep::ok(z, a) }",
    )
    .unwrap();
    let action = &doc.validation_actions["__mw_1_C_A_"];
    assert_eq!(action["params"]["__mw_receiver"], "ref(edge)");
    assert_eq!(action["body"][0]["expr"], "__mw_1_C_A(__mw_receiver, z, a)");
    assert_eq!(action["body"][1]["expr"], "dep.ok(z, a)");
    assert!(doc.external_calls[0].keys.is_empty());
    assert_eq!(doc.external_calls[0].arity, 2);
    assert_eq!(doc.doc["actions"]["__mw_1_C_A"]["required_perm"], "read");
    assert!(doc.doc["actions"].get("__mw_1_C_A_").is_none());
}

#[test]
fn presence_is_local_to_the_success_path_and_ends_at_effects() {
    let base = "pack p @1 component C on node { n:int }
                fn ok() on C -> bool { return true }
                fn positive() on C -> bool { return self:C.n > 0 } ";
    parse(&format!(
        "{base} view V(x:node) {{project where x has C {{ok:x:C.ok()}}}}"
    ))
    .unwrap();
    for body in [
        "check (x has C and x:C.ok()) or x:C.ok()",
        "check x:C.positive() check x:C.ok()",
        "guard x has C set x:C.n = 1 check x:C.ok()",
    ] {
        let src = format!("{base} action Run(x:node) requires write {{ {body} }}");
        assert!(parse(&src)
            .unwrap_err()
            .message
            .contains("guard the receiver"));
    }
}

#[test]
fn repeated_calls_share_one_expansion_budget() {
    let mut src = String::from("pack p @1 component C on node {} ");
    for i in 0..25 {
        let next = i + 1;
        src.push_str(&format!(
            "action A{i}() on C requires write {{call self:C.A{next}() call self:C.A{next}()}} "
        ));
    }
    src.push_str("action A25() on C requires write {}");
    assert_eq!(
        parse(&src).unwrap_err().message,
        "member expansion exceeds blueprint budget"
    );
}
