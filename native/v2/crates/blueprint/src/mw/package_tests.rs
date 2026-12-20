use super::*;
use crate::package::Header;
use serde_json::json;

fn header() -> Header {
    Header {
        name: "demo.test".into(),
        version: 7,
        name_span: Span {
            start: 10,
            end: 14,
            line: 2,
            col: 1,
            file: 0,
        },
        dependencies: vec![],
    }
}

#[test]
fn top_level_statements_share_one_initializer_in_filename_order() {
    let doc = parse_package(
        &header(),
        &[
            ("b.mw", "edge door from hall to hall { Door {} }"),
            ("a.mw", "node hall {} component Door on edge {}"),
        ],
    )
    .unwrap();
    let body = &doc.doc["actions"]["Initialize"]["body"];
    assert_eq!(body[0]["bind"], "hall");
    assert_eq!(body[1]["bind"], "door");
    assert_eq!(
        doc.locate("actions.Initialize.body.1.components.Door").file,
        2
    );
    let conflict = parse_package(
        &header(),
        &[
            ("a.mw", "node hall {}"),
            ("b.mw", "action Initialize() requires write {}"),
        ],
    )
    .unwrap_err();
    assert_eq!(conflict.span.file, 2);
    assert!(conflict.message.contains("a.mw"));
}

#[test]
fn one_namespace_and_one_lowering_preserve_inline_origins() {
    let caller = "guide {entry:[Read] note:'一' note:'二'}
view Read() {project where node has C {n: double(node:C.value())}}
action Run(x:node) requires write {call x:C.Put(3)}";
    let members = "fn value() on C -> int {return self:C.n}
action Put(v:int) on C requires write {
  guard v > 0
  set self:C.n = double(v)
}
action Unused() on C requires write {check true}";
    let definitions = "component C on node {n:int}
fn double(n:int) -> int {return n * 2}";
    let doc = parse_package(
        &header(),
        &[("末.mw", definitions), ("A.mw", caller), ("a.mw", members)],
    )
    .unwrap();
    let single = parse(&format!(
        "pack demo.test @7\n{caller}\n{members}\n{definitions}"
    ))
    .unwrap();
    assert_eq!(doc.doc, single.doc);
    assert_eq!(
        doc.blueprint().unwrap().canonical_bytes(),
        single.blueprint().unwrap().canonical_bytes()
    );
    assert_eq!(doc.validation_actions, single.validation_actions);
    assert_eq!(doc.doc["guide"]["entry"], json!(["demo.test.Read"]));
    for (rule, file, line, token) in [
        ("guide.entry[0]", 1, 1, "Read"),
        ("views.Read.body.0.fields.n", 1, 2, "double"),
        ("demo.test.actions.Run.body[0].expr", 1, 3, "Put"),
        ("actions.Run.body[1].expr", 2, 3, ">"),
        ("actions.Run.body[2]", 2, 4, "set"),
        ("actions.Run.body[2].value", 2, 4, "double"),
        ("actions.__mw_1_C_Unused.body.1.expr", 2, 6, "true"),
        ("predicates.__mw_1_C_value.expr", 2, 1, "n"),
        ("components.C.fields.n", 3, 1, "n"),
        ("predicates.double.expr", 3, 2, "*"),
        ("predicates.__mw_resultdouble", 3, 2, "fn"),
    ] {
        let span = doc.locate(rule);
        assert_eq!((span.file, span.line), (file, line), "{rule}");
        let source = [caller, members, definitions][file - 1];
        assert_eq!(&source[span.start..span.end], token, "{rule}");
    }
}

#[test]
fn manifest_and_qualified_calls_keep_their_own_coordinates_after_round_trip() {
    let mut h = header();
    let dep = Span {
        start: 50,
        end: 54,
        line: 6,
        col: 2,
        file: 0,
    };
    h.dependencies = vec![
        ("z.base".into(), 4, dep),
        ("a".into(), 2, Span { line: 7, ..dep }),
    ];
    let src = "// 外部调用\nfn 距离() -> int {return z.base::distance(3)}";
    let doc = parse_package(&h, &[("a.mw", ""), ("b.mw", src)]).unwrap();
    let doc = Document::from_authoring_json(&doc.authoring_json()).unwrap();
    assert_eq!(doc.locate(""), h.name_span);
    assert_eq!(doc.locate("pack.id"), h.name_span);
    assert_eq!(
        doc.doc["requires"],
        json!([{"id":"z.base","version":4},{"id":"a","version":2}])
    );
    assert_eq!(
        doc.locate("demo.test.requires[1].version"),
        h.dependencies[1].2
    );
    let mut error =
        meanwhile_model::KernelError::new(meanwhile_model::ErrorCode::CompileError, "missing");
    error.span = Some(doc.blueprint().unwrap().span("requires.0"));
    let (_, missing) = check_calls(std::slice::from_ref(&doc)).unwrap_err();
    assert_eq!(missing.span, dep);
    assert!(missing.message.contains("z.base/4"));
    let wrong = parse("pack z.base @1").unwrap();
    let docs = [wrong, doc];
    assert_eq!(check_calls(&docs).unwrap_err().1.span, dep);
    let [_, doc] = docs;
    let base = parse("pack z.base @4 fn distance(x:int, y:int) -> int {return x - y}").unwrap();
    let docs = [base, doc];
    let (index, diagnostic) = Diagnostic::from_kernel(&docs, &error);
    assert_eq!((index, diagnostic.span), (1, dep));
    let (index, diagnostic) = check_calls(&docs).unwrap_err();
    assert_eq!(index, 1);
    let span = diagnostic.span;
    assert_eq!((span.file, span.line, span.col), (2, 2, 24));
    assert_eq!(&src[span.start..span.end], "z");
    assert!(diagnostic.message.contains("expects 2"));
}

#[test]
fn section_named_pack_does_not_mask_member_spans() {
    let mut h = header();
    h.name = "actions".into();
    let doc = parse_package(&h, &[("a.mw", "action Run() requires read {check true}")]).unwrap();
    for rule in ["actions.Run.body.0", "actions.actions.Run.body[0]"] {
        assert_eq!(doc.locate(rule).file, 1);
    }
}

#[test]
fn reactions_are_numbered_across_files_in_byte_order() {
    let mut files = [
        ("末.mw", "on D {}"),
        ("a.mw", "on C {}"),
        ("Z.mw", "on A {}\non B {} // end"),
    ];
    let doc = parse_package(&header(), &files).unwrap();
    files.reverse();
    let other = parse_package(&header(), &files).unwrap();
    assert_eq!(doc.authoring_json(), other.authoring_json());
    assert_eq!(
        doc.doc,
        parse("pack demo.test @7 on A {} on B {} on C {} on D {}")
            .unwrap()
            .doc
    );
    for (i, expected) in [(1, 1), (1, 2), (2, 1), (3, 1)].into_iter().enumerate() {
        let span = doc.locate(&format!("reactions[{i}].on"));
        assert_eq!((span.file, span.line), expected);
    }
}

#[test]
fn duplicate_diagnostics_identify_both_files_including_empty_guides_and_fields() {
    for (first, second) in [
        ("guide {}", "guide {title:'two'}"),
        ("component C on node {n:int}", "component C on node {n:int}"),
        ("fn n() -> int {return 0}", "fn n() -> int {return 1}"),
        (
            "fn n() on C -> int {return 0}",
            "action n() on C requires read {}",
        ),
        ("query Q() {project {}}", "view Q() {project {}}"),
        ("native fn n() -> int", "fn n() -> int {return 0}"),
    ] {
        let source = format!("\n  {first}");
        let err = parse_package(&header(), &[("b.mw", second), ("a.mw", &source)]).unwrap_err();
        assert_eq!((err.span.file, err.span.line, err.span.col), (2, 1, 1));
        assert!(err.message.contains("first at a.mw:2:3"), "{err}");
    }
    let field = "component C on node {\n  n:int}";
    let member = "fn n() on C -> int {return 0}";
    for (a, b, pos) in [(field, member, "2:3"), (member, field, "1:1")] {
        let err = parse_package(&header(), &[("a.mw", a), ("b.mw", b)]).unwrap_err();
        assert_eq!(err.span.file, 2);
        assert!(err.message.contains(&format!("a.mw:{pos}")), "{err}");
    }
}

#[test]
fn file_boundaries_and_header_restrictions_are_strict() {
    assert!(parse_package(&header(), &[]).is_err());
    assert!(parse_package(&header(), &[("a.mw", ""), ("a.mw", "")]).is_err());
    for source in [
        "pack demo.test @7",
        "use base @1",
        "use base as b",
        "event E() use base::C",
    ] {
        let err = parse_package(&header(), &[("a.mw", ""), ("b.mw", source)]).unwrap_err();
        assert_eq!(err.span.file, 2);
        assert!(err.message.contains("pack.toml"));
        assert_eq!(syntax_member(source)[0].message, err.message);
    }
    let half = "component 测试 on node {";
    let err = parse_package(&header(), &[("a.mw", half), ("b.mw", "}")]).unwrap_err();
    assert_eq!(
        (err.span.file, err.span.start, err.span.end),
        (1, half.len(), half.len())
    );
    let err = parse_package(&header(), &[("a.mw", "// 注释"), ("b.mw", "\n事件 !")]).unwrap_err();
    assert_eq!(
        (err.span.file, err.span.line, err.span.col, err.span.start),
        (2, 2, 4, 8)
    );
}

#[test]
fn call_failures_point_at_the_call_not_the_declaration() {
    let a = "component C on node {}\nfn later(x:int) -> int {return x}\n\
             action Go() on C requires write {call self:C.Back()}";
    for (b, token, message) in [
        ("fn bad() -> int {return later()}", "later", "expects 1"),
        (
            "action Run(x:node) requires read {call x:C.Go()}",
            "Go",
            "same permission",
        ),
        (
            "action Back() on C requires write {call self:C.Go()}",
            "Go",
            "recursive",
        ),
    ] {
        let err = parse_package(&header(), &[("a.mw", a), ("b.mw", b)]).unwrap_err();
        assert_eq!(err.span.file, 2);
        assert_eq!(&b[err.span.start..err.span.end], token);
        assert!(err.message.contains(message), "{err}");
    }
}

#[test]
fn member_analysis_has_no_synthetic_items_and_recovers_at_declarations() {
    assert!(analyze_member("").items.is_empty());
    assert!(syntax_member("fn f() -> int {return later()}").is_empty());
    assert!(!syntax_diagnostics("fn f() -> int {return later()}").is_empty());
    let src = "// 中文\npack p @1\nuse b @1\ncomponent C on node {n:}\nfn f() on C -> int {return self:C.n}\n'";
    let analysis = analyze_member_at(src, 9);
    assert_eq!(analysis.diagnostics.len(), 4);
    assert!(analysis.diagnostics.iter().all(|d| d.span.file == 9));
    assert!(analysis
        .tokens
        .iter()
        .chain(&analysis.comments)
        .all(|t| t.span.file == 9));
    assert_eq!(analysis.comments.len(), 1);
    assert_eq!(analysis.tokens.last().unwrap().span.start, src.len() - 1);
    assert_eq!(
        analysis
            .items
            .iter()
            .map(|i| i.complete)
            .collect::<Vec<_>>(),
        [false, false, false, true]
    );
    let item = &analysis.items[3];
    assert_eq!(analysis.tokens[item.tokens.start].text, "fn");
    assert!(item
        .roles
        .iter()
        .any(|(i, r)| *r == SourceRole::Owner && analysis.tokens[*i].text == "C"));
}

#[test]
fn legacy_spans_remain_wire_compatible() {
    let legacy = json!({"start":0,"end":4,"line":1,"col":1});
    let span: Span = serde_json::from_value(legacy.clone()).unwrap();
    assert_eq!(span.file, 0);
    assert_eq!(serde_json::to_value(span).unwrap(), legacy);
    assert_eq!(parse("pack p @1").unwrap().locate(""), span);
    assert_eq!(syntax_member("pack p @1")[0].span.file, 1);
    assert_eq!(analyze_member("event E()").tokens[0].span.file, 1);
}
