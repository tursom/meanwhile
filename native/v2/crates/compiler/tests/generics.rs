#![forbid(unsafe_code)]

use meanwhile_blueprint::mw::{analyze_source, parse, parse_package, syntax_diagnostics};
use meanwhile_blueprint::package::parse_header;
use meanwhile_compiler::{compile_mw, compile_pack_set};

const CHECKS: &str = include_str!("../../../../../packs/std/checks/blueprint.mw");

fn reject(source: &str) -> String {
    match parse(source) {
        Err(e) => e.message,
        Ok(doc) => compile_mw(&[doc]).unwrap_err().1.message,
    }
}

#[test]
fn bounded_instances_work_across_packages_and_keep_the_public_wire_format() {
    let source = r#"pack demo.numeric @1
use std.checks @1
node days { std.checks::Range<int> { lower: 1, upper: 7300 } }
view Observe(rule: node, days: int) {
    project {
        selected: rule has std.checks::Range<int>,
        upper: rule:std.checks::Range<int>.upper,
        allowed: std.checks::accepts<int>(rule, days),
        ratio: std.checks::within<rational>(rational("2/6"), null, rational("1/3")),
        amount: std.checks::within<decimal>(decimal("0.01"), decimal("0.01"), null),
        open: std.checks::ordered<float>(0.0, null),
    }
}"#;
    let docs = [parse(CHECKS).unwrap(), parse(source).unwrap()];
    let plan = compile_mw(&docs).unwrap();
    assert_eq!(plan.comp_schemas.len(), 4);
    let wire = docs
        .iter()
        .map(|d| d.blueprint().unwrap())
        .collect::<Vec<_>>();
    assert_eq!(
        plan.pack_digest,
        compile_pack_set(&wire).unwrap().pack_digest
    );
    for (from, to, expected) in [
        ("accepts<int>", "accepts<str>", "std.checks::accepts<str>"),
        ("upper: 7300", "upper: 7300.0", "Optional(Int)"),
        ("rule, days)", "rule, 3.0)", "expected Int"),
        ("Range<int>", "Range<bool>", "component"),
        ("use std.checks @1", "", "std.checks"),
    ] {
        let bad = source.replace(from, to);
        let (index, error) =
            compile_mw(&[parse(CHECKS).unwrap(), parse(&bad).unwrap()]).unwrap_err();
        assert_eq!(index, 1);
        assert!(error.message.contains(expected), "{error}");
    }
}

#[test]
fn concrete_fields_receiver_and_calls_share_the_same_type_argument() {
    let source = r#"pack demo.generic @1
component Box<T> on node { T: T, history: [T?] }
fn identity<T>(value: T) -> T { return value }
fn read<T>() on Box<T> -> T { return identity<T>(self:Box<T>.T) }
view Read(row: node, x: int, y: int) {
    project where row has Box<int> {
        value: row:Box<int>.read(), smaller: x < y, text: "Box<T>",
    }
}"#;
    let info = analyze_source(source);
    assert!(info.diagnostics.is_empty());
    assert_eq!(info.items.len(), 5);
    assert!(info
        .items
        .iter()
        .all(|item| item.complete && item.roles.windows(2).all(|r| r[0].0 <= r[1].0)));
    let doc = parse(source).unwrap();
    assert_eq!(
        doc.doc["views"]["Read"]["body"][0]["fields"]["text"],
        "\"Box<T>\""
    );
    let plan = compile_mw(&[doc]).unwrap();
    assert_eq!(plan.comp_schemas.len(), 8);
    assert!(
        reject(&source.replace("identity<T>(self", "identity<int>(self")).contains("expected Int")
    );
}

#[test]
fn signature_order_and_cross_member_forward_references_are_stable() {
    let header = parse_header("[package]\nname = \"demo.pair\"\nversion = 1\n").unwrap();
    let uses = (
        "a.mw",
        "node a { Pair<str,int> { first: first<str,int>(\"key\", 1), second: 7 } }",
    );
    let defs = ("z.mw", "component Pair<Z,A: number> on node { first: Z, second: A }\nfn first<Z,A: number>(z: Z, a: A) -> Z { return z }");
    let a = parse_package(&header, &[uses, defs]).unwrap();
    let b = parse_package(&header, &[defs, uses]).unwrap();
    assert_eq!(a.doc, b.doc);
    assert_eq!(compile_mw(&[a]).unwrap().comp_schemas.len(), 32);
    let bad = uses.1.replace("second: 7", "second: false");
    let (_, err) =
        compile_mw(&[parse_package(&header, &[(uses.0, &bad), defs]).unwrap()]).unwrap_err();
    assert_eq!((err.span.file, err.span.line), (1, 1));
}

#[test]
fn bad_bounds_and_unused_bodies_are_not_silently_accepted() {
    for bad in [
        "component Bad<> on node {}",
        "component Bad<T,T> on node {}",
        "component Bad<T,U,V> on node {}",
        "component Bad<int> on node {}",
        "component Bad<T: unknown> on node {}",
        "component Bad<T> on node {} component Bad on node {}",
        "component __mw_generic_1_X_int on node {}",
        "fn id<T>(x: T) -> T { return x } fn id(x: int) -> int { return x }",
        "fn abs<T: number>(x: T) -> T { return x }",
        "fn f<T: number>() -> T { return 0 }",
        "fn f<T>(x: T) -> T { return x + x }",
        "fn f<T: number>(x: T) -> T { return f<T>(x) }",
        "fn f<T: number>(x: T) -> T { return x } fn bad() -> str { return f<str>(\"x\") }",
    ] {
        assert!(!reject(&format!("pack demo @1 {bad}")).is_empty());
    }
    let large = format!(
        "pack demo @1 component Bulk<T,U> on node {{ {} }}",
        (0..900).map(|n| format!("v{n}: T,")).collect::<String>()
    );
    assert!(reject(&large).contains("budget"));
    assert!(syntax_diagnostics("pack demo @1 fn id<T>(x: T) -> T { return x }").is_empty());
}
