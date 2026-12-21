#![forbid(unsafe_code)]

use meanwhile_blueprint::{
    mw::{parse, parse_package, syntax_diagnostics},
    package::parse_header,
    BlueprintDoc,
};
use meanwhile_compiler::{compile_mw, compile_pack_set};

const RULES: &str = include_str!("../../../../../packs/std/checks/blueprint.mw");
const SHOP: &str = include_str!("../../../../../docs/v2/examples/checks.mw");

fn reject(body: &str) -> String {
    match parse(&format!("pack demo @1\n{body}")) {
        Err(e) => e.message,
        Ok(doc) => compile_mw(&[doc]).unwrap_err().1.message,
    }
}

#[test]
fn numeric_bounds_are_rules_not_field_modifiers() {
    for declaration in [
        "component C { n: int min 0 }",
        "component C on node { n: float max 1 }",
        "component C on edge { n: int? min 1 max 9 = null }",
        "facet C ordinary { n: int min 0 }",
    ] {
        let source = format!("pack demo @1 {declaration}");
        assert!(parse(&source).is_err(), "{declaration}");
        assert!(!syntax_diagnostics(&source).is_empty());
    }
    let source = "pack demo @1 component C on node { min: int, max: int, check Sorted: min <= max }";
    compile_mw(&[parse(source).unwrap()]).unwrap();
}

#[test]
fn checks_are_normalized_in_the_digest_and_omitted_in_old_documents() {
    let doc = parse(SHOP).unwrap();
    assert!(syntax_diagnostics(SHOP).is_empty());
    let mut wire = [
        parse(RULES).unwrap().blueprint().unwrap(),
        doc.blueprint().unwrap(),
    ];
    let plan = compile_pack_set(&wire).unwrap();
    assert_eq!(plan.value_checks["demo.shop.Price"].len(), 2);
    assert_eq!(plan.value_checks["demo.shop.Offer::Window"].len(), 1);
    assert_eq!(
        plan.component_checks[&plan.comp_by_name["demo.shop.Offer"]].len(),
        2
    );
    assert_eq!(
        plan.pack_digest,
        compile_mw(&[parse(RULES).unwrap(), doc])
            .unwrap()
            .pack_digest
    );
    let digest = |docs: &[BlueprintDoc]| compile_pack_set(docs).unwrap().pack_digest;
    wire[1]
        .value_types
        .get_mut("Price")
        .unwrap()
        .checks
        .insert("NonNegative".into(), "( cents>=0 )".into());
    assert_eq!(digest(&wire), plan.pack_digest);
    wire[1]
        .value_types
        .get_mut("Price")
        .unwrap()
        .checks
        .insert("NonNegative".into(), "cents > 0".into());
    let changed = digest(&wire);
    assert_ne!(changed, plan.pack_digest);
    wire[1]
        .components
        .get_mut("Offer")
        .unwrap()
        .checks
        .remove("KeyRequired");
    assert_ne!(digest(&wire), changed);

    let old = parse("pack demo @1 component X { v:int } component C on node { x:X }").unwrap();
    assert!(!old.json().contains("checks"));
    let explicit = BlueprintDoc::from_yaml(
        r#"
format: meanwhile.blueprint/2
pack: { id: demo, version: 1 }
value_types:
  X: { fields: { v: { type: int } }, checks: {} }
components:
  C: { target: node, fields: { x: { type: X } }, checks: {} }
"#,
    )
    .unwrap();
    assert_eq!(digest(&[old.blueprint().unwrap()]), digest(&[explicit]));
}

#[test]
fn definitions_may_be_forward_declared_local_anonymous_or_generic() {
    let header = parse_header("[package]\nname = \"demo.local\"\nversion = 1\n").unwrap();
    let body = r#"
        component Pair<T: number> { left: T, right: T, check Sorted: le<T>(left, right) }
        component C on node {
            check: bool,
            age: component { days: int, check Positive: days > 0 },
            interval: Pair<int>,
            check Valid: check and age.days >= interval.left
        }
        action Verify(v: bool) requires read { check v }
    "#;
    let doc = parse_package(
        &header,
        &[
            ("a.mw", body),
            ("z.mw", "fn le<T: number>(x:T, y:T) -> bool {return x <= y}"),
        ],
    )
    .unwrap();
    let plan = compile_mw(&[doc]).unwrap();
    assert_eq!(plan.value_checks.len(), 5);
    assert!(plan.value_checks["demo.local.C::__mw_field_age"].contains_key("Positive"));
}

#[test]
fn rejected_even_when_unused_or_hidden_in_short_circuit_or_helper() {
    for bad in [
        "component C on node { target: node, check X: target has C }",
        "component C on node { n:int, check X: true or exists x has C }",
        "component C on node {} component R { x:node, check X: helper(x) } fn helper(x:node) -> bool { return x has C }",
        "component C on node { n:int, check X: node:C.n > 0 }",
        "component C { x:edge, check X: x.source() == x.target() }",
    ] {
        let error = reject(bad);
        assert!(error.contains("only read candidate fields"), "{bad}: {error}");
    }
}

#[test]
fn check_names_arguments_and_results_are_checked_in_the_owner_scope() {
    for (bad, expected) in [
        ("component C {check Ok: true check Ok: false}", "duplicate"),
        ("component C {n: int, check Ok: n}", "expected Bool"),
        ("component C {n: bool?, check Ok: n}", "expected Bool"),
        ("component C {n:int, check Ok: bad > 0}", "bad"),
        ("component C {n:int, check Ok: positive(n)} fn positive(v:str) -> bool {return len(v)>0}", "expected Str"),
        ("component C {x:component {v:int}, check Ok: x.unknown == 2}", "undeclared field"),
        ("component C {check Ok: true n: int}", "precede checks"),
    ] {
        let msg = reject(bad);
        assert!(msg.contains(expected), "{bad}: {msg}");
    }
}

#[test]
fn standard_documents_cannot_bypass_purity_or_silently_overwrite_rules() {
    let json = r#"{"format":"meanwhile.blueprint/2","pack":{"id":"demo","version":1},"components":{"C":{"target":"node","checks":{"Valid":"has(node, C)"}}}}"#;
    let doc = BlueprintDoc::from_json(json).unwrap();
    let errors = compile_pack_set(&[doc]).unwrap_err();
    assert_eq!(
        errors[0].span.as_ref().unwrap().rule,
        "components.C.checks.Valid"
    );
    let duplicate = json.replace("\"has(node, C)\"", r#""true","Valid":"false""#);
    assert!(BlueprintDoc::from_json(&duplicate).is_err());
}
