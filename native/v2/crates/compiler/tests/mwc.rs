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
fn suggest_predicate_labels_in_source_order_but_lower_in_sorted_order() {
    let src = "pack p @1 predicate ok() = f(z:1, wrong:2) predicate f(z:int, a:int) = z > a";
    assert!(parse(src)
        .unwrap_err()
        .message
        .ends_with("named arguments: z, a"));
    let doc = parse(&src.replace("wrong", "a")).unwrap();
    assert_eq!(doc.doc["predicates"]["ok"]["expr"], "f(2, 1)");
}

#[test]
fn cross_pack_labels_are_checked_before_positional_lowering_is_published() {
    let base = parse("pack demo.base @1 predicate positive(value:int) = value > 0").unwrap();
    let user =
        parse("pack demo.test @1 use demo.base @1\npredicate ok() = demo.base::positive(wrong: 1)")
            .unwrap();
    let (index, error) = compile_mw(&[base, user]).unwrap_err();
    assert_eq!((index, error.span.line), (1, 2));
    assert!(error.message.contains("named arguments: value"));
}
