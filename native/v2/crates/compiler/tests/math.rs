#![forbid(unsafe_code)]

use meanwhile_blueprint::{mw::parse, ExprOp, MathFn, PureBuiltin};
use meanwhile_compiler::{compile_mw, compile_pack_set};

const MATH: &str = include_str!("../../../../../packs/std/math/blueprint.mw");

#[test]
fn native_calls_lower_directly_and_keep_types_and_dependency_scope() {
    let source = r#"pack demo @1
        use std.math @1
        component Sample on node { x: float = -2e-1, check XRange: x >= -1.0 and x <= 1.0 }
        view Results(x: float) {
            project {
                distance: std.math::hypot(x, float(4)),
                circle: std.math::PI * x * x,
                rounded: std.math::round_int(x),
                smaller: std.math::min(decimal("0.01"), decimal("1.0")),
                sign: std.math::sign(rational("-2/3")),
                bounded: std.math::clamp(x, -1.0, 1.0),
                exact: match x { -1.5 => true, _ => false },
            }
        }"#;
    let docs = [parse(MATH).unwrap(), parse(source).unwrap()];
    let plan = compile_mw(&docs).unwrap();
    assert!(plan
        .expr_plans
        .iter()
        .flat_map(|p| &p.ops)
        .any(|op| matches!(
            op, ExprOp::CallBuiltin(_, PureBuiltin::Math(MathFn::Hypot), args) if args.len() == 2
        )));
    let raw = docs
        .iter()
        .map(|d| d.blueprint().unwrap())
        .collect::<Vec<_>>();
    assert_eq!(
        plan.pack_digest,
        compile_pack_set(&raw).unwrap().pack_digest
    );
    for bad in [
        source.replace("use std.math @1", ""),
        source.replace("float(4)", "4"),
        source.replace("float(4)", "4.0, 3.0"),
        source.replace("-1.0, 1.0", "-1, 1"),
        source.replace("-1.5 =>", "-1 =>"),
        source.replace("-1.5 =>", "-1.5 | -15e-1 =>"),
        source.replace("std.math::PI", "std.math::E(1)"),
    ] {
        let result = parse(&bad)
            .and_then(|doc| compile_mw(&[parse(MATH).unwrap(), doc]).map_err(|(_, e)| e));
        assert!(result.is_err(), "{bad}");
    }
}

#[test]
fn locked_predicate_named_float_still_runs_its_body() {
    let doc = meanwhile_blueprint::BlueprintDoc::from_yaml(
        "format: meanwhile.blueprint/2
pack: {id: demo, version: 1}
predicates:
  float: {params: {n: int}, expr: 'n + 1'}
  result: {params: {}, expr: 'float(2) + 3'}",
    )
    .unwrap();
    compile_pack_set(&[doc]).unwrap();
}

#[test]
fn even_unused_or_wire_only_natives_require_an_exact_registered_signature() {
    let source = "pack std.math @1 native fn sqrt(x: float) -> float";
    for bad in [
        source.replace("std.math", "user.math"),
        source.replace("@1", "@2"),
        source.replace("sqrt", "system"),
        source.replace("x: float", "x: int"),
        source.replace("-> float", "-> int"),
        format!("{source} fn sqrt(x: float) -> float {{ return x }}"),
    ] {
        let doc = parse(&bad).unwrap().blueprint().unwrap();
        let errors = compile_pack_set(&[doc]).unwrap_err();
        assert!(errors[0].message.contains("native signature"), "{bad}");
    }
}
