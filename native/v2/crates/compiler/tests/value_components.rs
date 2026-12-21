#![forbid(unsafe_code)]

use meanwhile_blueprint::mw::{parse, parse_package, syntax_diagnostics};
use meanwhile_blueprint::package::parse_header;
use meanwhile_compiler::{compile_mw, compile_pack_set};

const SOURCE: &str = include_str!("../../../../../docs/v2/examples/values.mw");

fn reject(body: &str, expected: &str) {
    let source = format!("pack demo @1\n{body}");
    let message = match parse(&source) {
        Err(e) => e.message,
        Ok(doc) => compile_mw(&[doc]).unwrap_err().1.message,
    };
    assert!(message.contains(expected), "{body}: {message}");
}

#[test]
fn exported_types_are_nominal_and_do_not_allocate_component_slots() {
    assert!(syntax_diagnostics(SOURCE).is_empty());
    let doc = parse(SOURCE).unwrap();
    let wire = doc.blueprint().unwrap();
    assert_eq!(wire.components["Offer"].fields["sale"].ty, "Price");
    assert_eq!(wire.value_types["Offer::Window"].fields["begin"].ty, "int");
    assert_eq!(wire.value_types["Banner::Window"].fields["width"].ty, "int");
    let plan = compile_mw(&[doc]).unwrap();
    assert_eq!(plan.comp_by_name.len(), 2);
    assert_eq!(plan.value_types.len(), 5);
    let fields = &plan.comp_schemas[&plan.comp_by_name["demo.values.Offer"]].fields;
    assert_eq!(fields["window"].ty, "record(demo.values.Offer::Window)");
    assert_eq!(fields["last"].ty, "optional(record(demo.values.Price))");
    assert_eq!(
        plan.pack_digest,
        compile_pack_set(&[wire]).unwrap().pack_digest
    );
    let changed = parse(&SOURCE.replace("cents >= 0", "cents >= 1")).unwrap();
    assert_ne!(
        plan.pack_digest,
        compile_mw(&[changed]).unwrap().pack_digest
    );
}

#[test]
fn forward_references_shadowing_and_parameter_projection_survive_lowering() {
    let header = parse_header("[package]\nname = \"demo.lookup\"\nversion = 1\n").unwrap();
    let uses = (
        "a.mw",
        r#"
        component Row on node {
            part: Outer,
            component Outer { sub: Key }
            component Key { value: int }
            component Unused { label: str }
            weight: Quantity<int>,
        }
        node r { Row { part: { sub: {value: 5} }, weight: { amount: 2 } } }
        fn amount(q: Quantity<int>) -> int { return q.amount }
        fn read() on Row -> int { return self:Row.part.sub.value }
        view Read(row: node, key: Key) { project {
            k: key.value, part: row:Row.read(), w: amount(row:Row.weight),
        } }
    "#,
    );
    let defs = (
        "z.mw",
        "component Key {value: str} component Quantity<T: number> {amount: T}",
    );
    let doc = parse_package(&header, &[uses, defs]).unwrap();
    let plan = compile_mw(&[doc]).unwrap();
    assert_eq!(plan.comp_schemas.len(), 1);
    assert_eq!(plan.comp_schemas.values().next().unwrap().fields.len(), 2);
    assert_eq!(
        plan.value_types["demo.lookup.Row::Outer"].fields["sub"].ty,
        "record(demo.lookup.Row::Key)"
    );
    assert_eq!(
        plan.value_types["demo.lookup.Key"].fields["value"].ty,
        "str"
    );
}

#[test]
fn imported_values_require_a_dependency_and_allow_cross_pack_projection() {
    let base = "pack base.data @1 component Money { cents: int }";
    let source = r#"pack demo @1 use base.data @1
        component Item on node { price: base.data::Money }
        node n { Item { price: { cents: 6 } } }
        view Read(n: node) { project { amount: n:Item.price.cents } }
    "#;
    let compile = |source: &str| compile_mw(&[parse(base).unwrap(), parse(source).unwrap()]);
    assert!(compile(source).is_ok());
    for bad in [
        source.replace("use base.data @1", ""),
        source.replace("base.data::", ""),
    ] {
        assert!(compile(&bad).is_err());
    }
}

#[test]
fn optional_and_list_edges_break_required_cycles_but_cannot_be_dereferenced() {
    let source = r#"pack demo @1
        component Tree { children: [Tree] = [], next: Tree? = null }
        component Data on node { root: Tree }
        node r { Data { root: { children: [{}, {next: {}}] } } }
    "#;
    compile_mw(&[parse(source).unwrap()]).unwrap();
    for suffix in ["children.next", "next.children"] {
        let bad = format!("{source} view V(r: node) {{project {{bad: r:Data.root.{suffix}}}}}");
        let e = compile_mw(&[parse(&bad).unwrap()]).unwrap_err();
        assert!(e.1.message.contains("non-null value component"));
    }
    reject(
        "component X { y: Y } component Y { x: X }",
        "required value cycle",
    );
    reject("component X { x: X }", "required value cycle");
}

#[test]
fn entity_and_local_type_boundaries_are_enforced_even_for_unused_definitions() {
    reject(
        "component C on node { a: component { value: int }, b: __mw_field_a }",
        "unknown type",
    );
    for (bad, expected) in [
        (
            "component C on node { component Local {} } component D on node { x: Local }",
            "unknown type Local",
        ),
        (
            "component C on node { component T {} component T {} }",
            "duplicate",
        ),
        (
            "component C on node { component T { oops: Missing } }",
            "unknown type",
        ),
        (
            "component C on node { component T on node {} }",
            "expected '{'",
        ),
        (
            "component X on node {} component C on node { x: X }",
            "unknown type X",
        ),
        ("component X {} node n { X {} }", "unresolved reference"),
        (
            "component X {} component C on node requires X {}",
            "unresolved reference",
        ),
        ("component X {} component X on node {}", "conflicting"),
        ("component X {} enum X { yes }", "conflicting"),
        (
            "component X { value: int, check Positive: value }",
            "expected Bool",
        ),
    ] {
        reject(bad, expected);
    }
}

#[test]
fn nested_definitions_and_constructors_have_explicit_resource_limits() {
    let definitions = format!("{}{}", "component T {".repeat(34), "}".repeat(34));
    reject(&definitions, "nesting or name limit");
    let items = vec!["{}"; 65].join(",");
    reject(
        &format!("component R {{}} component C on node {{ rows: [R] }} node n {{ C {{ rows: [{items}] }} }}"),
        "compiler limits",
    );
}

#[test]
fn constructor_and_write_paths_reject_invalid_shapes_and_structural_copies() {
    let defs = "component A { k: int } component B { k: int } component Row on node { a: A, b: B? = null }";
    for (bad, expected) in [
        ("node n { Row { a: {} } }", "missing required field"),
        ("node n { Row { a: { k: true } } }", "expected Int"),
        ("node n { Row { a: { k: 1, k: 2 } } }", "duplicate field"),
        ("node n { Row { a: { extra: 1 } } }", "undeclared field"),
        (
            "action F(n: node) requires write { set n:Row.a.bad = 1 }",
            "undeclared field",
        ),
        (
            "action F(n: node) requires write { set n:Row.b = n:Row.a }",
            "Record",
        ),
        (
            "action F(n: node) requires write { set n:Row.a.k = false }",
            "expected Int",
        ),
        (
            "view V(n: node) { project { k: n:Row.a.k.extra } }",
            "non-null value component",
        ),
    ] {
        reject(&format!("{defs} {bad}"), expected);
    }
}
