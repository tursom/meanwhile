//! Native-only coverage: the authoring executable needs neither PyO3 nor Python.
use meanwhile_blueprint::mw::{lex, parse, TokenKind};
use meanwhile_compiler::compile_mw;
use std::io::Write;
use std::process::{Command, Output, Stdio};

fn run(command: &str, source: &str) -> Output {
    let mut child = Command::new(env!("CARGO_BIN_EXE_mwc"))
        .args([command, "-"])
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    child
        .stdin
        .take()
        .unwrap()
        .write_all(source.as_bytes())
        .unwrap();
    child.wait_with_output().unwrap()
}

#[test]
fn lossless_tokens_have_byte_ranges_and_unicode_columns() {
    let source = "// 示例\r\npack test @1\nview V() { project { label: '蓝🦀' } }";
    let tokens = lex(source).unwrap();
    assert_eq!(tokens[0].kind, TokenKind::Comment);
    let mut offset = 0;
    for token in &tokens {
        assert_eq!(token.span.start, offset);
        offset = token.span.end;
        assert_eq!(&source[token.span.start..offset], token.text);
    }
    assert_eq!(offset, source.len());
    let close = tokens.iter().find(|t| t.text == "}").unwrap();
    assert_eq!(close.span.line, 3);
    assert_eq!(
        close.span.col,
        "view V() { project { label: '蓝🦀' ".chars().count() + 1
    );
}

#[test]
fn editor_recovery_cannot_export_a_partial_document() {
    let src = "pack broken @1\ncomponent A on node { x: }\nenum Broken {}";
    let syntax = run("syntax", src);
    let errors = String::from_utf8(syntax.stderr).unwrap();
    assert!(!syntax.status.success());
    assert!(
        errors.contains("-:2:") && errors.contains("-:3:"),
        "{errors}"
    );
    for command in ["export", "check"] {
        let out = run(command, src);
        assert!(!out.status.success() && out.stdout.is_empty());
    }
}

#[test]
fn check_validates_unreachable_actions_without_exporting_them() {
    let src = "pack demo @1\ncomponent C on node { n: int }\naction Bad() on C requires write { set self:C.n = false }";
    let export = run("export", src);
    assert!(export.status.success());
    let json = String::from_utf8(export.stdout).unwrap();
    assert!(!json.contains("\"actions\"") && !json.contains("locations"));
    let check = run("check", src);
    assert!(!check.status.success());
    let errors = String::from_utf8(check.stderr).unwrap();
    assert!(
        errors.contains("-:3:") && errors.contains("expected Int"),
        "{errors}"
    );
    let valid = run("check", &src.replace("false", "2"));
    assert!(valid.status.success() && valid.stdout.is_empty());
}

#[test]
fn ordinary_functions_preserve_source_order_not_map_order() {
    let src =
        "pack p @1 fn ok() -> bool { return f(1, 2) } fn f(z:int, a:int) -> bool { return z > a }";
    let doc = parse(src).unwrap();
    assert!(doc.doc["predicates"]["ok"]["expr"]
        .as_str()
        .unwrap()
        .contains("f(1, 2)"));
    assert!(parse(&src.replace("1, 2", "a: 2, z: 1")).is_err());
    compile_mw(&[doc]).unwrap();
}

#[test]
fn cross_pack_calls_are_checked_at_the_call_site() {
    let base =
        parse("pack demo.base @1 fn positive(value:int) -> bool { return value > 0 }").unwrap();
    let user = parse(
        "pack demo.test @1 use demo.base @1\nfn ok() -> bool { return demo.base::positive() }",
    )
    .unwrap();
    let (index, error) = compile_mw(&[base, user]).unwrap_err();
    assert_eq!((index, error.span.line), (1, 2));
    assert!(error.message.contains("expects 1"));
}

#[test]
fn unicode_and_match_coverage() {
    let src = r#"pack demo.state @1
enum 状态 { "甲", "乙", "丙" }
component 单据 on node { 进度: 状态 }
fn 名称() on 单据 -> str {
    return match self:单据.进度 { "甲" | "乙" => "待办", "丙" => "完成" }
}
view 详情(单: node) { project { 结果: 单:单据.名称() } }"#;
    compile_mw(&[parse(src).unwrap()]).unwrap();
    for bad in [
        src.replace("enum", "open enum"),
        src.replace("\"丙\" }", "\"丙\", \"丁\" }"),
        src.replace("\"丙\" =>", "\"丁\" =>"),
        src.replace("\"丙\" =>", "1 =>"),
        src.replace("\"完成\"", "1"),
    ] {
        assert!(compile_mw(&[parse(&bad).unwrap()]).is_err(), "{bad}");
    }
    for bad in [
        src.replace("demo.state", "中文包"),
        src.replace("\"丙\" =>", "\"乙\" =>"),
        src.replace("\"甲\" | \"乙\" =>", "_ =>"),
        src.replace("单据", "单\u{200d}据"),
    ] {
        assert!(parse(&bad).is_err(), "{bad}");
    }
}

#[test]
fn boolean_and_ordered_matches_require_coverage() {
    for (expr, ok) in [
        ("match flag { true => 1, false => 0 }", true),
        ("match flag { false => 0 }", false),
        ("match flag { 1 => 2, _ => 3 }", false),
        ("match { flag => 1, not flag => 2, _ => 3 }", true),
        ("match { 1 => 2, _ => 3 }", false),
        ("match { flag => 1 }", false),
        ("match 1 { 1 => 1, -2 => 2, _ => 3 }", true),
        ("match 1 { 1 => 1 }", false),
    ] {
        let src = format!("pack p @1 fn 测试(flag: bool) -> int {{ return {expr} }}");
        let result = parse(&src).and_then(|doc| compile_mw(&[doc]).map_err(|(_, d)| d));
        assert_eq!(result.is_ok(), ok, "{expr}: {:?}", result.err());
    }
}
