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
    let errors = recover(&tokens, Mode::Standalone);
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
fn collection_syntax_requires_one_source_and_the_right_projection_shape() {
    for expr in [
        "sum x has C",
        "min x has C where true",
        "max x has C {}",
        "forall x has C { true, false }",
        "count x has C { 1 }",
        "exists x has C where true { true }",
        "sum x in a C { 1 }",
        "count x in a -> C -> D",
        "exists node has C",
        "count __mw_item has C",
    ] {
        let src = format!("pack p @1 fn f() -> int {{ return {expr} }}");
        assert!(parse(&significant(&src).unwrap()).is_err(), "{expr}");
    }
}

#[test]
fn collections_cannot_nest_in_sources_filters_or_projections() {
    for expr in [
        "count x in f(count y has C) -> Link",
        "exists x has C where not (exists y has D)",
        "sum x has C { match { true => count y has D, _ => 0 } }",
        "forall x has C { exists x -[:Link]-> a }",
        "exists a -[:Link]-> b where count x has C > 0",
        "exists (sum x has C { 1 }) -[:Link]-> b",
        "exists a -[:Link]-> b where exists a -[:Link]-> b",
    ] {
        let src = format!("pack p @1 fn f() -> int {{ return {expr} }}");
        let error = parse(&significant(&src).unwrap()).err().unwrap();
        assert!(error.message.contains("nested"), "{expr}: {error}");
    }
}

#[test]
fn collection_context_is_restored_after_parser_recovery() {
    let syntax = crate::mw::analyze_source(
        "pack p @1
         index i on C where not (exists x has C) order by (n)
         fn broken() -> int { return sum x has C { count y has D } }
         fn ok() -> int { return count y has C where y has D }",
    );
    assert_eq!(syntax.diagnostics.len(), 2);
    assert!(syntax.diagnostics[0].message.contains("index filters"));
    assert!(syntax.diagnostics[1].message.contains("nested"));
    assert!(syntax.items.last().unwrap().complete);
}

#[test]
fn truncated_argument_lookahead_is_safe() {
    let tokens = significant("pack p @1 fn p() -> int { return f(x:a.b::C.value) }").unwrap();
    for end in 0..tokens.len() - 1 {
        let prefix = &tokens[..end];
        assert_eq!(
            parse(prefix).is_err(),
            !recover(prefix, Mode::Standalone).is_empty()
        );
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

#[test]
fn match_blocks_share_loop_depth_and_recover_at_declarations() {
    let nested = |n| {
        format!(
            "pack p @1 action A() requires write {{ step x:C.n to 1 using i limit 2 {{ {}check {}true{} }} }}",
            "match { _ => {".repeat(n),
            "not ".repeat(MAX_DEPTH),
            "}}".repeat(n)
        )
    };
    // Each match adds braces for both the arm table and its block.
    crate::mw::parse(&nested(MAX_DEPTH / 2 - 1)).unwrap();
    let err = crate::mw::parse(&nested(MAX_DEPTH / 2)).unwrap_err();
    assert!(err.message.contains("nesting limit"));
    let analysis = crate::mw::analyze_source(
        "pack p @1
        action Broken(m:Media) requires write { match m { .image(pic) => { guard true } } }
        fn ok(m:Media) -> str { return match m { .image(pic) => pic.url, _ => '' } }",
    );
    assert_eq!(analysis.diagnostics.len(), 1);
    assert!(analysis.items.last().unwrap().complete);
}

#[test]
fn malformed_matches_and_binding_collisions_are_source_errors() {
    for arms in [
        "",
        "_ => {}, true => {}",
        "true => 1, false => {}",
        "true => { a: 1 }",
        "true => { guard true }",
        "true => {} false => {}",
        ".image(pic) => { let pic = 1 }",
        ".image(pic) => { match m { .video(pic) => {} } }",
        ".image(m) => {}",
        ".image(pic) | .video(clip) => {}",
        ".image | .video(clip) => {}",
        ".image(pic) => {}, .image(other) => {}",
        ".image() => {}",
        ".image(a,b) => {}",
        ".image(__mw_local1) => {}",
        ".image(_) => {}",
        ".image(node) => {}",
    ] {
        let src =
            format!("pack p @1 action Run(m:Media) requires write {{ match m {{ {arms} }} }}");
        assert!(parse(&significant(&src).unwrap()).is_err(), "{arms}");
    }
    for body in [
        "match { true => {} }",
        "let item = m match m { .image(item) => {} }",
        "check match m { .image(m) => true, _ => false }",
        "check match m { .image(pic) => { check true }, _ => false }",
        "check match m { .image(pic) | .video(clip) => true, _ => false }",
        "check exists x has C where match m { .image(x) => true, _ => false }",
    ] {
        let src = format!("pack p @1 action Run(m:Media) requires write {{ {body} }}");
        assert!(parse(&significant(&src).unwrap()).is_err(), "{body}");
    }
}

#[test]
fn guide_is_contextual_and_references_have_source_roles() {
    let src = "pack p @1
        guide {
            focus: {guide: base::Status? from Current}
            entry: [base.ui::Home]
            lenses: {lens: {when: ready(guide) views: [More]}}
            components: {base::Card: {fields: {label: 'name'}}}
            note when x:C.visible(): 'ok'
        }
        fn guide(title:int) -> int { return title }
        view guide(guide:int) { guide {when: guide > 0} project {guide:guide} }
        action note(bind:int) requires write { let focus = guide(bind) }";
    let syntax = crate::mw::analyze_source(src);
    assert!(syntax.diagnostics.is_empty(), "{:?}", syntax.diagnostics);
    assert!(syntax.items.iter().all(|i| i.complete));
    let names = |role| {
        syntax.items[1]
            .roles
            .iter()
            .filter(|(_, r)| *r == role)
            .map(|(i, _)| syntax.tokens[*i].text)
            .collect::<Vec<_>>()
    };
    assert_eq!(names(SourceRole::Parameter), ["guide"]);
    assert_eq!(names(SourceRole::Type), ["base"]);
    assert_eq!(names(SourceRole::View), ["Current", "base", "More"]);
    assert_eq!(names(SourceRole::Component), ["base", "C"]);
    assert_eq!(names(SourceRole::Primary), ["ready", "guide", "x"]);
    assert_eq!(names(SourceRole::Arguments), ["(", "("]);
}

#[test]
fn guide_rejects_duplicate_unknown_misplaced_and_malformed_items() {
    for decl in [
        "guide {} guide {}",
        "guide {title:'a' title:'b'}",
        "guide {notes:[]}",
        "guide {rules:[] rules:[]}",
        "guide {entry:['View']}",
        "guide {focus:{}}",
        "guide {focus:{x:int, x:str}}",
        "guide {focus:{self:node}}",
        "guide {focus:{x:[int]}}",
        "guide {focus:{x:int from Q default 2}}",
        "guide {lenses:{l:{label:'L'}}}",
        "guide {lenses:{l:{views:[]}, l:{views:[]}}}",
        "guide {components:{C:{}, p::C:{}}}",
        "guide {components:{C:{fields:{x:'a', x:'b'}}}}",
        "guide {components:{C:{when:true}}}",
        "guide {note when x:C.n > 1: false}",
        "action A() requires write {guide {confirm:1}}",
        "action A() requires write {guide {fields:{}}}",
        "action A() requires write {guide {bind:{x:'a'}}}",
        "action A() requires write {guard true guide {}}",
        "view V() {guide {} guide {} project {}}",
        "view V() {guide {hide_empty:yes} project {}}",
        "view V() {guide {alias:'a' alias:'b'} project {}}",
        "view V() {guide {confirm:true} project {}}",
        "query Q() {guide {bind:{x:a,x:b}} project {}}",
        "query Q() {guide {when_blocked:'no'} project {}}",
        "query Q() {guide {after:'next'} project {}}",
        "view V() {guide {after:'next'} project {}}",
        "query Q() {scan i limit 1 guide {} project {}}",
    ] {
        let source = format!("pack p @1 {decl}");
        let tokens = significant(&source).unwrap();
        assert!(parse(&tokens).is_err(), "{decl}");
        assert!(!recover(&tokens, Mode::Standalone).is_empty(), "{decl}");
    }
}

#[test]
fn broken_guides_do_not_leak_marks_or_expression_context() {
    let syntax = crate::mw::analyze_source(
        "pack p @1
         guide {note when : 'bad'}
         guide {note when ok: 'good'}
         view V() {guide {when: } project {}}
         view V() {guide {when: ok} project {x: 'value'}}",
    );
    assert_eq!(
        syntax
            .diagnostics
            .iter()
            .map(|e| e.span.line)
            .collect::<Vec<_>>(),
        [2, 4]
    );
    assert_eq!(
        syntax.items.iter().map(|i| i.complete).collect::<Vec<_>>(),
        [true, false, true, false, true]
    );
}
