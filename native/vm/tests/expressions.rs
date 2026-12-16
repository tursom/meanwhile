use meanwhile_vm::Plan;
use serde_json::{json, Value};

fn eval(expr: Value, values: Value) -> Result<Value, String> {
    Plan::compile(&expr)?.run(&values)
}

fn op(name: &str, args: Value) -> Value {
    json!({"op":name,"args":args})
}

fn ratio(n: i64, d: i64) -> Value {
    json!({"numerator":n,"denominator":d})
}

#[test]
fn retention_against_fixed_snapshots() {
    let elapsed = json!({"op":"delta_since","axis":"m0","anchor":"f2"});
    let loss = op(
        "floor",
        json!([{"op":"div","args":[elapsed,{"field":"f1"}]}]),
    );
    let expr = op("max", json!([0,{"op":"sub","args":[{"field":"f0"},loss]}]));
    let plan = Plan::compile(&expr).unwrap();
    for (now, result) in [(855, 70), (856, 69), (1095, 55), (1496, 29), (1960, 0)] {
        let values = json!({"m0":now,"f0":100,"f1":16,"f2":360});
        assert_eq!(plan.run(&values).unwrap(), result);
    }
}

#[test]
fn exact_arithmetic_and_rounding() {
    let third = op("div", json!([1, 3]));
    let sixth = op("div", json!([1, 6]));
    let neg = op("div", json!([-7, 3]));
    let half_max = op("div", json!([i64::MAX, 2]));
    for (name, args, expected) in [
        ("add", json!([third, sixth]), ratio(1, 2)),
        ("sub", json!([third, sixth]), ratio(1, 6)),
        ("div", json!([third, 2]), ratio(1, 6)),
        ("div", json!([third, sixth]), ratio(2, 1)),
        ("mul", json!([third, 3]), ratio(1, 1)),
        ("floor", json!([neg]), json!(-3)),
        ("ceil", json!([neg]), json!(-2)),
        ("floor", json!([half_max]), json!(4611686018427387903_i64)),
        ("ceil", json!([i64::MIN]), json!(i64::MIN)),
        ("min", json!([1, third]), ratio(1, 3)),
        ("max", json!([1, third]), json!(1)),
        ("clamp", json!([third, 0, 100]), ratio(1, 3)),
        ("eq", json!([third, sixth]), json!(false)),
        ("lt", json!([neg, 0]), json!(true)),
        ("lte", json!([third, sixth]), json!(false)),
        ("gt", json!([third, sixth]), json!(true)),
        ("gte", json!([third, third]), json!(true)),
        ("and", json!([true, false]), json!(false)),
        ("or", json!([false, true]), json!(true)),
        ("not", json!([false]), json!(true)),
        ("eq", json!([true, false]), json!(false)),
    ] {
        assert_eq!(eval(op(name, args), json!({})).unwrap(), expected, "{name}");
    }
}

#[test]
fn local_ratios_preserve_type_on_ties_and_round_trip_beyond_i128() {
    let local = json!({"field":"x"});
    let values = json!({"x":ratio(4,2)});
    assert_eq!(
        eval(op("min", json!([local, 2])), values.clone()).unwrap(),
        ratio(2, 1)
    );
    assert_eq!(
        eval(op("max", json!([2, local])), values.clone()).unwrap(),
        2
    );
    assert_eq!(eval(op("eq", json!([2, local])), values).unwrap(), true);
    let mut small = json!(1);
    for _ in 0..3 {
        small = op("div", json!([small, i64::MAX]));
    }
    let result = eval(small, json!({})).unwrap();
    assert_eq!(
        result["denominator"],
        num_bigint::BigInt::from(i64::MAX).pow(3).to_string()
    );
    assert_eq!(eval(local, json!({"x":result})).unwrap(), result);
}

#[test]
fn near_equal_ratios_need_no_recursive_comparison() {
    use num_bigint::BigInt;
    let (mut a, mut b) = (BigInt::from(0), BigInt::from(1));
    for _ in 0..5500 {
        (a, b) = (b.clone(), a + b);
    }
    // Consecutive convergents differ by 1 / (b * (a+b)).
    let x = json!({"numerator":a.to_string(),"denominator":b.to_string()});
    let y = json!({"numerator":b.to_string(),"denominator":(a+b).to_string()});
    let expr = op("lt", json!([{"field":"x"},{"field":"y"}]));
    assert_eq!(eval(expr, json!({"x":x,"y":y})).unwrap(), true);
}

#[test]
fn snapshots_are_flat_and_only_referenced_locals_are_read() {
    let f = json!({"field":"x"});
    let m = json!({"metric":"x"});
    for x in [
        json!(false),
        json!(true),
        json!(0),
        json!(i64::MIN),
        json!(i64::MAX),
    ] {
        assert_eq!(eval(x.clone(), json!({})).unwrap(), x);
        assert_eq!(eval(f.clone(), json!({"x":x,"unused":null})).unwrap(), x);
        assert_eq!(eval(m.clone(), json!({"x":x})).unwrap(), x);
    }
    assert!(eval(json!(1), Value::Null)
        .unwrap_err()
        .starts_with("E_INVALID_SCHEMA"));
    assert!(eval(f.clone(), json!({}))
        .unwrap_err()
        .starts_with("E_UNRESOLVED_SYMBOL"));
    for x in [
        json!(1.0),
        json!(null),
        json!("1"),
        json!([]),
        json!(u64::MAX),
        ratio(1, 0),
        ratio(1, -1),
        json!({"numerator":"01","denominator":2}),
        json!({"numerator":1,"denominator":2,"extra":0}),
        json!({"numerator":"9223372036854775808","denominator":1}),
    ] {
        let err = eval(f.clone(), json!({"x":x})).unwrap_err();
        assert!(err.contains("expected exact scalar"), "{x}: {err}");
    }
}

#[test]
fn invalid_elapsed_values_and_nonpositive_divisors() {
    let elapsed = json!({"op":"delta_since","axis":"m","anchor":"a"});
    for values in [
        json!({"m":4,"a":5}),
        json!({"m":0,"a":-1}),
        json!({"m":true,"a":0}),
        json!({"m":ratio(1,1),"a":0}),
        json!({"m":4,"a":ratio(0,1)}),
    ] {
        assert!(eval(elapsed.clone(), values)
            .unwrap_err()
            .contains("invalid elapsed"));
    }
    assert_eq!(eval(elapsed, json!({"m":0,"a":0})).unwrap(), 0);
    let div = op("div", json!([1,{"field":"x"}]));
    for x in [json!(0), json!(-1), ratio(-1, 3), ratio(0, 2)] {
        assert!(eval(div.clone(), json!({"x":x}))
            .unwrap_err()
            .contains("positive divisor"));
    }
}

#[test]
fn every_intermediate_result_is_checked() {
    let half = op("div", json!([1, 2]));
    for expr in [
        op("sub", json!([i64::MIN, 1])),
        op("mul", json!([i64::MIN, -1])),
        op("add", json!([i64::MAX, half])),
        op("sub", json!([i64::MIN, half])),
        op("div", json!([i64::MAX, half])),
        op("add", json!([i64::MAX, 1])),
    ] {
        let hide = op("min", json!([0, expr]));
        assert!(eval(hide, json!({}))
            .unwrap_err()
            .contains("arithmetic overflow"));
    }
}

#[test]
fn closed_shapes_and_types() {
    for expr in [
        json!({}),
        json!(null),
        json!([]),
        json!("true"),
        json!(0.5),
        json!(u64::MAX),
        json!({"field":"1"}),
        json!({"field":"_a"}),
        json!({"metric":"a".repeat(65)}),
        json!({"field":"x","metric":"m"}),
        json!({"op":"not","args":[true],"x":0}),
        json!({"op":"delta_since","axis":"m"}),
        json!({"op":"delta_since","axis":"m","anchor":0}),
        json!({"op":"add","args":null}),
        op("choose", json!([true, 1, 0])),
        op("eval", json!([])),
        op("min", json!([1])),
        op("not", json!([true, false])),
        op("clamp", json!([1, 2])),
    ] {
        assert!(
            Plan::compile(&expr)
                .unwrap_err()
                .starts_with("E_INVALID_SCHEMA"),
            "{expr}"
        );
    }
    for expr in [
        json!({"field":"a.b"}),
        json!({"metric":"s/m"}),
        json!({"field":"x","scope":"s"}),
    ] {
        assert!(Plan::compile(&expr)
            .unwrap_err()
            .starts_with("E_CROSS_SCOPE_DIRECT_REF"));
    }
    for expr in [
        op("eq", json!([true, 1])),
        op("lt", json!([false, true])),
        op("not", json!([0])),
        op("clamp", json!([0, 2, 1])),
        op("clamp", json!([1,{"field":"x"},3])),
        op("add", json!([1, false])),
    ] {
        assert!(Plan::compile(&expr)
            .unwrap_err()
            .starts_with("E_TYPE_MISMATCH"));
    }
    for name in ["eq", "add", "and", "lt"] {
        let expr = op(name, json!([{"field":"x"},{"field":"y"}]));
        assert!(eval(expr, json!({"x":false,"y":0}))
            .unwrap_err()
            .contains("incompatible operands"));
    }
}
