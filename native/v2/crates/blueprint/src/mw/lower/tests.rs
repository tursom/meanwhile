use crate::mw::{check_calls, parse, Document};
use serde_json::json;

#[test]
fn expression_variants_bind_members_calls_and_records_only_inside_their_arm() {
    let doc = parse(
        r#"pack app @1 use catalog @1
        fn describe(media: catalog::Media, fallback: str) -> str {
            return match media {
                .image(item) => catalog::url(item),
                .video(item) => match item.cover {
                    .image(pic) => pic.url + str(item.seconds), _ => fallback
                }
            }
        }
        view Details(m:catalog::Media) { project {
            value: match m { .image(image) => {image, label: image.url}, _ => {} },
            old: match { true => 1, _ => 0 }
        } }"#,
    )
    .unwrap();
    assert_eq!(
        doc.doc["predicates"]["describe"]["expr"],
        concat!(
            r#"__mw_resultdescribe(__mw_match(p00000, __mw_case(__mw_variant("image", "item")), catalog.url(item), "#,
            r#"__mw_case(__mw_variant("video", "item")), __mw_match(__mw_member(item, "cover"), "#,
            r#"__mw_case(__mw_variant("image", "pic")), __mw_member(pic, "url") + str(__mw_member(item, "seconds")), __mw_case(), p00001)))"#
        )
    );
    assert_eq!(doc.external_calls.len(), 1);
    assert_eq!(doc.external_calls[0].name, "catalog.url");
    let fields = &doc.doc["views"]["Details"]["body"][0]["fields"];
    assert_eq!(
        fields["value"],
        r#"__mw_match(m, __mw_case(__mw_variant("image", "image")), __mw_record("image", image, "label", __mw_member(image, "url")), __mw_case(), __mw_record())"#
    );
    assert_eq!(fields["old"], "choose(true, 1, 0)");
    doc.blueprint().unwrap();
}

#[test]
fn action_match_preserves_block_order_conditions_and_local_presence() {
    let src = "pack p @1
        component C on node {}
        fn ready() on C -> bool { return true }
        action Run(x:node, mode:Mode) requires write {
            match mode {
                .on | Mode.auto => {
                    match { x has C => { check x:C.ready() }, _ => {} }
                    let next = 1
                },
                _ => { let next = 2 },
            }
            let next = 3
        }";
    let doc = parse(src).unwrap();
    assert_eq!(
        doc.doc["actions"]["Run"]["body"],
        json!([
            {"op":"match", "selector":r#"__mw_match(mode, __mw_case(__mw_enum("", "on"), __mw_enum("Mode", "auto")), 0, __mw_case(), 1)"#,
             "arms":[[
                 {"op":"match", "selector":"__mw_when(has(x, C), 0, 1)",
                  "arms":[[{"op":"guard", "expr":"__mw_1_C_ready(x)"}], []]},
                 {"op":"let", "name":"next", "value":"1"}
             ], [{"op":"let", "name":"next", "value":"2"}]]},
            {"op":"let", "name":"next", "value":"3"}
        ])
    );
    doc.blueprint().unwrap();
    for broken in [
        src.replace("_ => {}", "_ => { check x:C.ready() }"),
        src.replace("let next = 1", "check x:C.ready()"),
    ] {
        let err = parse(&broken).unwrap_err();
        assert!(err.message.contains("guard the receiver"), "{err}");
    }
}

#[test]
fn reaction_snapshots_once_and_binds_payloads_in_independent_loop_arms() {
    let doc = parse(
        "pack p @1 use catalog @1
        event Start(root:node)
        on Start {
            for link in event.root -> Link scan 5 limit 3 {
                match catalog::media(link) {
                    .image(item) => { let copy = item emit Seen { url:copy.url } },
                    .video(item) => { check item.seconds > 0 },
                    _ => {},
                }
                check true
            }
        }",
    )
    .unwrap();
    assert_eq!(doc.external_calls.len(), 1);
    let body = &doc.doc["reactions"][0]["body"][0]["body"];
    assert_eq!(
        body,
        &json!([
            {"op":"let", "name":"__mw_local1", "value":"catalog.media(link)"},
            {"op":"match", "selector":r#"__mw_match(__mw_local1, __mw_case(__mw_variant("image", "__mw_local2")), 0, __mw_case(__mw_variant("video", "__mw_local3")), 1, __mw_case(), 2)"#,
             "arms":[[
                 {"op":"let", "name":"__mw_local2", "value":r#"__mw_payload(__mw_local1, "image")"#},
                 {"op":"let", "name":"copy", "value":"__mw_local2"},
                 {"op":"emit", "occurrence":"Seen", "fields":{"url":r#"__mw_member(copy, "url")"#}}
             ], [
                 {"op":"let", "name":"__mw_local3", "value":r#"__mw_payload(__mw_local1, "video")"#},
                 {"op":"guard", "expr":r#"__mw_member(__mw_local3, "seconds") > 0"#}
             ], []]},
            {"op":"guard", "expr":"true"}
        ])
    );
    assert_eq!(
        doc.locate("reactions[0].body[0].body[1].arms[1][1].expr")
            .line,
        7
    );
    doc.blueprint().unwrap();
}

#[test]
fn member_expansion_keeps_payload_and_actual_slots_distinct_per_call() {
    let doc = parse(
        "pack p @1 component C on node {}
        action Run(x:node, media:Media, item:str) requires write {
            call x:C.Show(media, item) call x:C.Show(media, item)
        }
        action Show(m:Media, title:str) on C requires write {
            match m {
                .image(item) => { call self:C.Use(item, title) },
                _ => { check match m { .image(item) => item.url == title, _ => true } }
            }
        }
        action Use(pic:Image, title:str) on C requires write { check pic.url == title }
        action Unused(m:Media) on C requires write { match m { .video(v) => {}, _ => {} } }",
    )
    .unwrap();
    let body = &doc.doc["actions"]["Run"]["body"];
    assert_ne!(body[1]["name"], body[4]["name"]);
    assert_ne!(body[2]["arms"][0][0]["name"], body[5]["arms"][0][0]["name"]);
    for i in [1, 4] {
        assert_eq!(body[i]["value"], "media");
        let arms = &body[i + 1]["arms"];
        let slot = arms[0][0]["name"].as_str().unwrap();
        assert_eq!(arms[0][1]["expr"], format!("__mw_1_C_Use(x, {slot}, item)"));
        assert_eq!(
            arms[0][2]["expr"],
            format!(r#"__mw_member({slot}, "url") == item"#)
        );
        let expr = arms[1][0]["expr"].as_str().unwrap();
        let binder = expr.split('"').nth(3).unwrap();
        assert!(crate::is_identifier(binder) && !binder.starts_with("__mw_") && binder != "item");
        assert!(expr.contains(&format!(r#"__mw_member({binder}, "url") == item"#)));
    }
    assert_eq!(
        doc.validation_actions["__mw_1_C_Unused"]["body"][2]["arms"][0][0]["op"],
        "let"
    );
    doc.validation_blueprint().unwrap();
}

#[test]
fn expression_binding_does_not_capture_an_ordinal_or_an_outer_binding() {
    let doc = parse(
        "pack p @1 fn show(m:Media) -> str {
        return match m { .image(mwBinder1) => match m {
            .image(p00000) => p00000.url + mwBinder1.url, _ => ''
        }, _ => '' }
    }",
    )
    .unwrap();
    let expr = doc.doc["predicates"]["show"]["expr"].as_str().unwrap();
    assert!(expr.contains(r#"__mw_match(p00000, __mw_case(__mw_variant("image", "mwBinder2")), __mw_member(mwBinder2, "url") + __mw_member(mwBinder1, "url")"#), "{expr}");
}

#[test]
fn payload_slots_cannot_be_named_forged_or_captured_by_another_arm() {
    for tail in [
        "check __mw_local1 == m",
        "let x = __mw_payload(m, 'image')",
        "check __mw_variant('image', 'x')",
        "check dep::__mw_payload(m, 'image')",
    ] {
        let source = format!(
            "pack p @1 action Run(m:Media) requires write {{
            match m {{ .image(pic) => {{}}, _ => {{}} }} {tail} }}"
        );
        assert!(parse(&source).is_err(), "{tail}");
    }
    for body in [
        "match m { .image(pic) => {}, _ => { let x = pic } }",
        "match m { .image(pic) => { let x = pic }, _ => {} } let y = x",
        "check match m { .image(pic) => true, _ => dep::ok(pic) }",
        "check match m { .image(pic) => true, _ => true } let x = pic",
    ] {
        let source = format!(
            "pack p @1 component C on node {{}}
            action Run(x:node, m:Media, pic:Image) requires write {{ call x:C.Show(m) }}
            action Show(m:Media) on C requires write {{ {body} }}"
        );
        let err = parse(&source).unwrap_err();
        assert!(
            err.message.contains("unbound member variable"),
            "{body}: {err}"
        );
    }
}

#[test]
fn enum_declarations_and_typed_defaults_keep_the_legacy_wire_shape() {
    let source = r#"pack demo.ui @1 use base.data @1
        enum State { idle, active, "old-value", }
        open enum Kind { basic }
        extend enum base.data::Slot { hat, 'old slot' }
        component Job on node {
            state: State = .idle,
            kind: Kind? = demo.ui::Kind.basic,
            slots: [base.data::Slot?]? = [.hat, null, base.data::Slot.head, "old slot"],
            label: str = "State.active"
        }
        facet Context ordinary { state: demo.ui::State = State.active }
        guide { focus: { current: State? default State.idle } }"#;
    let doc = parse(source).unwrap();
    assert_eq!(
        doc.doc["enums"]["State"]["values"],
        json!(["idle", "active", "old-value"])
    );
    assert_eq!(
        doc.doc["enums"]["Kind"],
        json!({"open":true, "values":["basic"]})
    );
    assert_eq!(
        doc.doc["extend_enums"]["base.data.Slot"]["values"],
        json!(["hat", "old slot"])
    );
    let fields = &doc.doc["components"]["Job"]["fields"];
    assert_eq!(fields["state"]["default"], "idle");
    assert_eq!(fields["kind"]["default"], "basic");
    assert_eq!(
        fields["slots"]["default"],
        json!(["hat", null, "head", "old slot"])
    );
    assert_eq!(fields["label"]["default"], "State.active");
    assert_eq!(
        doc.doc["scope_facets"]["Context"]["fields"]["state"]["default"],
        "active"
    );
    assert_eq!(doc.doc["guide"]["focus"]["current"]["default"], "idle");
    doc.blueprint().unwrap();
}

#[test]
fn enum_defaults_reject_type_erasure_including_list_items_and_focus() {
    for declaration in [
        "component Job on node { state: State = Other.idle }",
        "component Job on node { state: State? = other.ui::State.idle }",
        "component Job on node { state: other.ui::State = State.idle }",
        "component Job on node { states: [a::State?] = [null, b::State.idle] }",
        "component Job on node { states: [State] = .idle }",
        "component Job on node { label: str = .idle }",
        "component Job on node { labels: [str?] = [State.idle] }",
        "facet Context ordinary { state: State = Other.idle }",
        "guide { focus: { current: State? default Other.idle } }",
        "guide { focus: { current: node default .idle } }",
    ] {
        let source =
            format!("pack demo.ui @1 enum State {{ idle }} enum Other {{ idle }} {declaration}");
        let error = parse(&source).unwrap_err();
        assert!(error.message.contains("enum"), "{declaration}: {error}");
    }
}

#[test]
fn enum_symbols_are_reserved_expressions_even_inside_match_patterns() {
    let doc = parse(
        r#"pack demo.ui @1 use base.data @1
           enum State { idle, active }
           fn next(state: State) -> State {
               return match state { .idle | State.active => State.idle, _ => .active }
           }
           view V(slot: base.data::Slot) { project {
               code: match slot { base.data::Slot.head | "old slot" => 1, _ => 0 },
               ok: slot == base.data::Slot.head,
               legacy: "State.idle"
           } }"#,
    )
    .unwrap();
    assert_eq!(
        doc.doc["predicates"]["next"]["expr"],
        r#"__mw_resultnext(__mw_match(p00000, __mw_case(__mw_enum("", "idle"), __mw_enum("State", "active")), __mw_enum("State", "idle"), __mw_case(), __mw_enum("", "active")))"#
    );
    let fields = &doc.doc["views"]["V"]["body"][0]["fields"];
    assert_eq!(
        fields["code"],
        r#"__mw_match(slot, __mw_case(__mw_enum("base.data.Slot", "head"), "old slot"), 1, __mw_case(), 0)"#
    );
    assert_eq!(
        fields["ok"],
        r#"slot == __mw_enum("base.data.Slot", "head")"#
    );
    assert_eq!(fields["legacy"], r#""State.idle""#);
    assert!(doc.external_calls.is_empty());
    doc.blueprint().unwrap();
}

#[test]
fn enum_initializers_and_inline_arguments_preserve_symbol_identity() {
    let doc = parse(
        "pack p @1
         enum State { source, target }
         component Job on node { state: State }
         node job { Job { state: .source } }
         action Change(state: State) on Job requires write { set self:Job.state = state }
         action Run(job: node) requires write { call job:Job.Change(State.target) }
         event Changed(state: State)
         on Changed when event.state == .target { check true }",
    )
    .unwrap();
    let actions = &doc.doc["actions"];
    assert_eq!(
        actions["Initialize"]["body"][0]["components"]["Job"]["state"],
        r#"__mw_enum("", "source")"#
    );
    assert_eq!(
        actions["Run"]["body"][1]["value"],
        r#"__mw_enum("State", "target")"#
    );
    assert_eq!(
        doc.doc["reactions"][0]["where"],
        r#"event.state == __mw_enum("", "target")"#
    );
}

#[test]
fn enum_patterns_are_not_arbitrary_expressions_or_source_calls() {
    for expr in [
        "match state { .idle | .idle => 1 }",
        "match state { State.idle => 1, State.idle => 2 }",
        "match state { next(state) => 1 }",
        "match state { event.state => 1 }",
        "match state { .idle + 1 => 1 }",
        "__mw_enum('State', 'idle')",
        "other::__mw_enum('State', 'idle')",
        "State.idle()",
    ] {
        let source = format!("pack p @1 view V(state: State) {{ project {{ value: {expr} }} }}");
        assert!(parse(&source).is_err(), "{expr}");
    }
}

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
fn collection_reductions_preserve_outer_slots_and_qualified_components() {
    let doc = parse(
        "pack p @1 use demo.base @1
         fn total(account:node) -> int {
             return sum order has Withdrawal where order:Withdrawal.account == account {
                 order:FundsHold.remainingCents
             }
         }
         view V(account:node) {
             project where exists x has demo.base::Order {
                 n: count x has Withdrawal where x:Withdrawal.account == account,
                 all: forall x has Withdrawal { x has FundsHold },
                 low: min x has demo.base::Order { x:demo.base::Order.amount },
                 high: max x has FundsHold { x:FundsHold.remainingCents }
             }
         }",
    )
    .unwrap();
    assert_eq!(
        doc.doc["predicates"]["total"]["expr"],
        "__mw_resulttotal(__mw_collect(sum, nodes, Withdrawal, true, get(__mw_item, Withdrawal.account) == p00000, get(__mw_item, FundsHold.remainingCents)))"
    );
    let project = &doc.doc["views"]["V"]["body"][0];
    assert_eq!(
        project["where"],
        "__mw_collect(exists, nodes, demo.base.Order, true, true, true)"
    );
    assert_eq!(
        project["fields"],
        json!({
            "n": "__mw_collect(count, nodes, Withdrawal, true, get(__mw_item, Withdrawal.account) == account, true)",
            "all": "__mw_collect(forall, nodes, Withdrawal, true, true, has(__mw_item, FundsHold))",
            "low": "__mw_collect(min, nodes, demo.base.Order, true, true, get(__mw_item, demo.base.Order.amount))",
            "high": "__mw_collect(max, nodes, FundsHold, true, true, get(__mw_item, FundsHold.remainingCents))"
        })
    );
    doc.blueprint().unwrap();
}

#[test]
fn collection_bindings_do_not_capture_seeds_outer_slots_or_legacy_edges() {
    let doc = parse(
        "pack p @1 use demo.base @1
         fn count() -> int { return 7 }
         fn weight(item:node) -> int {
             return count() + sum item in item:Bag.owner -> demo.base::Carries
                 where item has Load { item:Load.weight } + item:Load.weight
         }
         view V(actor:node) { project {
             incoming: exists x in actor <- Carries where x == node,
             both: count x in actor <-> Carries,
             old: exists actor -[link:demo.base::Carries]-> node where link.source() == actor,
             anonymous: exists actor -[:Carries]-> node
         } }",
    )
    .unwrap();
    assert_eq!(
        doc.doc["predicates"]["weight"]["expr"],
        "__mw_resultweight(count() + __mw_collect(sum, out, demo.base.Carries, get(p00000, Bag.owner), has(__mw_item, Load), get(__mw_item, Load.weight)) + get(p00000, Load.weight))"
    );
    assert_eq!(
        doc.doc["views"]["V"]["body"][0]["fields"],
        json!({
            "incoming": "__mw_collect(exists, in, Carries, actor, __mw_item == node, true)",
            "both": "__mw_collect(count, both, Carries, actor, true, true)",
            "old": "__mw_exists(actor, node, demo.base.Carries, __mw_source(edge) == actor)",
            "anonymous": "__mw_exists(actor, node, Carries, true)"
        })
    );
}

#[test]
fn collection_presence_facts_are_scoped_to_each_candidate() {
    let base = "pack p @1 component C on node {} fn ok() on C -> bool { return true }";
    let view = |expr| format!("{base} view V(a:node) {{ project {{ ok: {expr} }} }}");
    parse(&view("forall x has C where x:C.ok() { x:C.ok() }")).unwrap();
    parse(&view(
        "forall x in a -> Link where x has C and x:C.ok() { x:C.ok() }",
    ))
    .unwrap();
    for expr in [
        "forall x in a -> C { x:C.ok() }",
        "(exists x has C) and forall y has D { y:C.ok() }",
        "(count x has D where a has C) > 0 and a:C.ok()",
    ] {
        let err = parse(&view(expr)).unwrap_err();
        assert!(err.message.contains("guard the receiver"), "{expr}: {err}");
    }
    for expr in [
        "exists x has C where __mw_item == a",
        "__mw_collect(count, nodes, C, true, true, true)",
        "sum x has C { random(1, 2) }",
    ] {
        assert!(parse(&view(expr)).is_err(), "{expr}");
    }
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

#[test]
fn pack_guide_qualifies_references_and_resolves_forward_functions() {
    let src = "pack demo.ui @1 use base.data @1
         guide {
             title:'面板' role:'浏览'
             focus:{x:node from Current, y:edge? from base.data::Link,
                    n:int default -1, s:base.data::Status? default null,}
             entry:[Home, base.data::All,] rules:['one', 'two',]
             lenses:{main:{label:'主' summary:'详情'
                 when: ready(x) and x has C and x:C.ok() views:[Home, base.data::All,]},}
             components:{C:{label:'本地' summary:'详情' fields:{n:'数量',}}, base.data::D:{},}
             note:'first'
             note when x:C.n > n: 'second'
             note when base.data::test(x): 'third'
         }
         fn ready(x:node) -> bool { return x has C }
         fn ok() on C -> bool { return true }
         component C on node {n:int}";
    let doc = parse(src).unwrap();
    assert_eq!(
        doc.doc["guide"],
        json!({
            "title":"面板", "role":"浏览",
            "focus":{
                "x":{"type":"ref(node)","from_query":"demo.ui.Current"},
                "y":{"type":"optional(ref(edge))","from_query":"base.data.Link"},
                "n":{"type":"int","default":-1},
                "s":{"type":"optional(base.data.Status)","default":null}
            },
            "rules":["one","two"], "entry":["demo.ui.Home","base.data.All"],
            "lenses":{"main":{
                "label":"主", "summary":"详情",
                "when":"ready(x) and has(x, C) and __mw_1_C_ok(x)",
                "views":["demo.ui.Home","base.data.All"]
            }},
            "components":{
                "demo.ui.C":{"label":"本地","summary":"详情","fields":{"n":"数量"}},
                "base.data.D":{}
            },
            "notes":[{"text":"first"}, {"when":"get(x, C.n) > n","text":"second"},
                     {"when":"base.data.test(x)","text":"third"}]
        })
    );
    for (path, reference) in [
        ("guide.focus.x.from_query", "Current"),
        ("guide.entry[1]", "base"),
        ("guide.lenses.main.views.0", "Home"),
        ("guide.components.demo.ui.C", "C"),
    ] {
        let span = doc.locate(path);
        assert_eq!(&src[span.start..span.end], reference, "{path}");
    }
    assert_eq!(doc.locate("guide.lenses.main.when").line, 8);
    assert_eq!(doc.locate("guide.notes[1].when").line, 11);
    assert_eq!(doc.external_calls[0].name, "base.data.test");
    assert_eq!(
        doc.blueprint().unwrap().guide.unwrap().focus["s"].default,
        Some(json!(null))
    );
}

#[test]
fn operation_guides_are_metadata_not_guards_or_query_steps() {
    let doc = parse(
        "pack p @1
         action A(a:int) requires write {
             guide {alias:'a' label:'A' summary:'go' when: ready(x) when_blocked:'no' after:'next'
                    confirm:false lens:'main' bind:{a:x,} params:{a:'value'}}
             guard a > 0 let b = a
         }
         query Q(a:int) {
             guide {alias:'q' label:'Q' summary:'read' when: x > 0 hide_empty:true
                    params:{a:'value'} fields:{result:'result'} bind:{a:x}}
             scan idx prefix (a) limit 1 project {result:a}
         }
         view V() {guide {when: ready(x)} project {n:1}}
         fn ready(x:int) -> bool {return x > 0}",
    )
    .unwrap();
    let action = &doc.doc["actions"]["A"];
    assert_eq!(
        action["guide"],
        json!({
            "alias":"a", "label":"A", "summary":"go", "when":"ready(x)", "when_blocked":"no",
            "after":"next", "confirm":false, "lens":"main", "bind":{"a":"x"}, "params":{"a":"value"}
        })
    );
    assert_eq!(action["guards"], json!(["a > 0"]));
    assert_eq!(action["body"], json!([{"op":"let","name":"b","value":"a"}]));
    let query = &doc.doc["queries"]["Q"];
    assert_eq!(
        query["guide"],
        json!({
            "alias":"q", "label":"Q", "summary":"read", "when":"x > 0", "hide_empty":true,
            "params":{"a":"value"}, "fields":{"result":"result"}, "bind":{"a":"x"}
        })
    );
    assert_eq!(query["body"][0]["op"], "index_range");
    assert_eq!(query["body"][1]["op"], "project");
    assert_eq!(doc.locate("queries.Q.guide.when").line, 8);
    assert_eq!(doc.locate("views.V.body.0").line, 12);
    let ast = doc.blueprint().unwrap();
    assert_eq!(
        ast.actions["A"].guide.as_ref().unwrap().after.as_deref(),
        Some("next")
    );
    assert_eq!(
        ast.views["V"].guide.as_ref().unwrap().when.as_deref(),
        Some("ready(x)")
    );
}

#[test]
fn empty_guide_blocks_preserve_unguided_json() {
    let src = "pack p @1 guide {} action A() requires read {guide {}}
               view V() {guide {} project {}} query Q() {guide {} project {}}";
    let legacy = parse(&src.replace("guide {}", "")).unwrap();
    let guided = parse(src).unwrap();
    assert_eq!(guided.json(), legacy.json());
    assert_eq!(
        serde_json::to_vec(&guided.blueprint().unwrap()).unwrap(),
        serde_json::to_vec(&legacy.blueprint().unwrap()).unwrap()
    );
}
