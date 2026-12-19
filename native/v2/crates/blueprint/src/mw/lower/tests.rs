use crate::mw::parse;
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
fn validation_only_actions_do_not_overwrite_public_actions() {
    let doc = parse(
        "pack p @1 component C on edge {}
         action __mw_1_C_A() requires read {}
         action A(z:int, a:str) on C requires write { check dep::ok(z:z, a:a) }",
    )
    .unwrap();
    let action = &doc.validation_actions["__mw_1_C_A_"];
    assert_eq!(action["params"]["__mw_receiver"], "ref(edge)");
    assert_eq!(action["body"][0]["expr"], "__mw_1_C_A(__mw_receiver, z, a)");
    assert_eq!(action["body"][1]["expr"], "dep.ok(a, z)");
    assert_eq!(doc.external_calls[0].keys, ["z", "a"]);
    assert_eq!(doc.doc["actions"]["__mw_1_C_A"]["required_perm"], "read");
    assert!(doc.doc["actions"].get("__mw_1_C_A_").is_none());
}

#[test]
fn presence_is_local_to_the_success_path_and_ends_at_effects() {
    let base = "pack p @1 component C on node { n:int }
                property ok on C -> bool { return true }
                property positive on C -> bool { return self:C.n > 0 } ";
    parse(&format!(
        "{base} view V(x:node) {{project where x has C {{ok:x:C.ok}}}}"
    ))
    .unwrap();
    for body in [
        "check (x has C and x:C.ok) or x:C.ok",
        "check x:C.positive check x:C.ok",
        "guard x has C set x:C.n = 1 check x:C.ok",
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
