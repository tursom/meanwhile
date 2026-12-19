#![forbid(unsafe_code)]

mod common;
use common::run;
use meanwhile_blueprint::{
    ExprOp::{self, *},
    Reg,
};
use meanwhile_model::{
    Decimal40, ErrorCode, FiniteF64, KernelError,
    Value::{self, *},
};
use meanwhile_vm::add;
use num_bigint::BigInt;
use num_rational::BigRational;

const A: Reg = Reg(0);
const B: Reg = Reg(1);
type Op = fn(Reg, Reg, Reg) -> ExprOp;

fn eval(op: Op, x: Value, y: Value) -> Result<Value, KernelError> {
    run(vec![
        LoadConst(A, x),
        LoadConst(B, y),
        op(A, A, B),
        Return(A),
    ])
}

fn dec(n: &str) -> Value {
    Decimal(n.parse().unwrap())
}
fn ratio(n: i64, d: i64) -> Value {
    Rational(BigRational::new(n.into(), d.into()))
}
fn float(n: f64) -> Value {
    Float(FiniteF64::new(n).unwrap())
}

#[test]
fn checked_i64_arithmetic_including_min_value_and_truncating_division() {
    for (op, expected) in [
        (Add as Op, -4),
        (Sub, -10),
        (Mul, -21),
        (Div, -2),
        (Mod, -1),
        (Neg, 7),
    ] {
        assert_eq!(eval(op, Int(-7), Int(3)), Ok(Int(expected)));
    }
    assert_eq!(eval(Sub, Int(i64::MIN), Int(i64::MIN)), Ok(Int(0)));
    for (op, a, b) in [
        (Add as Op, i64::MAX, 1),
        (Sub, i64::MIN, 1),
        (Mul, i64::MAX, 2),
        (Div, i64::MIN, -1),
        (Mod, i64::MIN, -1),
        (Neg, i64::MIN, 0),
    ] {
        assert_eq!(
            eval(op, Int(a), Int(b)).unwrap_err().code,
            ErrorCode::SchemaInvalid
        );
    }
    assert_eq!(
        add(&Int(i64::MAX), &Int(1)),
        eval(Add, Int(i64::MAX), Int(1))
    );
}

#[test]
fn zero_divisor_and_domain_errors_are_structured() {
    let malformed = Rational(BigRational::new_raw(1.into(), 0.into()));
    assert!(add(&malformed, &ratio(1, 1)).is_err());
    assert!(eval(Mul, malformed, ratio(1, 1)).is_err());
    for zero in [Int(0), dec("0"), ratio(0, 1), float(-0.0)] {
        for op in [Div as Op, Mod] {
            assert_eq!(
                eval(op, zero.clone(), zero.clone()).unwrap_err().code,
                ErrorCode::SchemaInvalid
            );
        }
    }
    for op in [Add as Op, Sub, Mul, Div, Mod, Eq, Ne, Lt, Le, Gt, Ge] {
        assert!(eval(op, Int(1), dec("1")).is_err());
        assert!(eval(op, ratio(1, 1), Int(1)).is_err());
        assert!(eval(op, dec("1"), ratio(1, 1)).is_err());
        assert!(eval(op, float(1.0), Int(1)).is_err());
        assert!(eval(op, dec("1"), float(1.0)).is_err());
        assert!(eval(op, float(1.0), ratio(1, 1)).is_err());
    }
    assert!(add(&Null, &Null).is_err());
    assert!(eval(Neg, Bool(false), Null).is_err());
}

#[test]
fn float_arithmetic_preserves_domain_and_rejects_overflow() {
    for (op, expected) in [
        (Add as Op, -3.5),
        (Sub, -7.5),
        (Mul, -11.0),
        (Div, -2.75),
        (Mod, -1.5),
        (Neg, 5.5),
    ] {
        assert_eq!(eval(op, float(-5.5), float(2.0)), Ok(float(expected)));
    }
    assert_eq!(eval(Mod, float(5.5), float(-2.0)), Ok(float(1.5)));
    let Float(zero) = eval(Neg, float(0.0), Null).unwrap() else {
        panic!("expected float");
    };
    assert_eq!(zero.get().to_bits(), 0);
    assert_eq!(add(&float(0.5), &float(0.25)), Ok(float(0.75)));
    for (op, rhs) in [
        (Add as Op, f64::MAX),
        (Sub, -f64::MAX),
        (Mul, 2.0),
        (Div, 0.5),
    ] {
        assert_eq!(
            eval(op, float(f64::MAX), float(rhs)).unwrap_err().code,
            ErrorCode::SchemaInvalid
        );
    }
}

#[test]
fn decimal_rounding_ties_carries_and_nonterminating_quotients() {
    let even = dec("1234567890123456789012345678901234567892");
    assert_eq!(add(&even, &dec("0.5")), Ok(even.clone()));
    assert_eq!(
        eval(
            Sub,
            dec("1234567890123456789012345678901234567893"),
            dec("0.5")
        ),
        Ok(even)
    );
    assert_eq!(
        eval(
            Add,
            dec("9999999999999999999999999999999999999999"),
            dec("0.5")
        ),
        Ok(dec("1e40"))
    );
    for (n, d, expected) in [
        ("2", "3", "0.6666666666666666666666666666666666666667"),
        ("1", "-7", "-0.1428571428571428571428571428571428571429"),
        (
            "1",
            "288230376151711744",
            "3.469446951953614188823848962783813476562e-18",
        ),
        ("1", "9999999999999999999999999999999999999999", "1e-40"),
        ("-50.05", "0.5", "-100.1"),
        ("0", "0.2", "0"),
    ] {
        assert_eq!(eval(Div, dec(n), dec(d)), Ok(dec(expected)));
    }
    assert_eq!(eval(Mul, dec("1.25"), dec("-0.08")), Ok(dec("-0.1")));
    assert_eq!(eval(Mod, dec("-10.75"), dec("2.5")), Ok(dec("-0.75")));
    assert_eq!(eval(Mod, dec("10"), dec("-0.3")), Ok(dec("0.1")));
    assert_eq!(eval(Neg, dec("-1.23"), Null), Ok(dec("1.23")));
}

#[test]
fn extreme_decimal_scales_stay_bounded_and_check_after_normalization() {
    let big = Decimal(Decimal40::new(1.into(), i32::MAX).unwrap());
    let small = Decimal(Decimal40::new(1.into(), i32::MIN).unwrap());
    assert_eq!(add(&big, &small), Ok(big.clone()));
    assert_eq!(
        eval(Sub, small.clone(), big.clone()),
        Ok(dec("-1e2147483647"))
    );
    assert_eq!(eval(Mod, small.clone(), big.clone()), Ok(small.clone()));
    assert_eq!(
        eval(Mod, big.clone(), dec("3e-2147483648")),
        Ok(small.clone())
    );
    assert_eq!(eval(Div, small.clone(), dec("1")), Ok(small.clone()));
    assert_eq!(
        eval(Mul, dec("2e-2147483648"), dec("0.5")),
        Ok(small.clone())
    );
    assert!(eval(Mul, big.clone(), dec("10")).is_err());
    assert!(eval(Div, small.clone(), big.clone()).is_err());
    assert!(eval(Div, big, small).is_err());
}

#[test]
fn rational_operations_are_exact_and_preserve_the_domain() {
    let a = ratio(7, 3);
    let b = ratio(-2, 5);
    for (op, expected) in [
        (Add as Op, ratio(29, 15)),
        (Sub, ratio(41, 15)),
        (Mul, ratio(-14, 15)),
        (Div, ratio(-35, 6)),
        (Mod, ratio(1, 3)),
        (Neg, ratio(-7, 3)),
    ] {
        assert_eq!(eval(op, a.clone(), b.clone()), Ok(expected));
    }
    let n = BigInt::from(10).pow(200);
    let x = Rational(BigRational::new(&n + 1, n.clone()));
    let y = Rational(BigRational::new(1.into(), n));
    assert_eq!(eval(Gt, x.clone(), ratio(1, 1)), Ok(Bool(true)));
    assert_eq!(add(&ratio(1, 1), &y), Ok(x.clone()));
    assert_eq!(eval(Sub, x, y), Ok(ratio(1, 1)));
}

#[test]
fn comparison_table_handles_equal_values_and_optional_nulls() {
    for (op, lt, eq, gt) in [
        (Eq as Op, false, true, false),
        (Ne, true, false, true),
        (Lt, true, false, false),
        (Le, true, true, false),
        (Gt, false, false, true),
        (Ge, false, true, true),
    ] {
        assert_eq!(eval(op, dec("-1.5"), dec("0")), Ok(Bool(lt)));
        assert_eq!(eval(op, ratio(2, 4), ratio(1, 2)), Ok(Bool(eq)));
        assert_eq!(eval(op, Str("b".into()), Str("a".into())), Ok(Bool(gt)));
        assert_eq!(eval(op, float(-2.0), float(-1.0)), Ok(Bool(lt)));
        assert_eq!(eval(op, float(0.0), float(-0.0)), Ok(Bool(eq)));
        assert_eq!(eval(op, float(2.0), float(1.0)), Ok(Bool(gt)));
    }
    assert_eq!(eval(Eq, Null, Null), Ok(Bool(true)));
    assert_eq!(eval(Ne, Null, Int(0)), Ok(Bool(true)));
    assert!(eval(Le, Null, Null).is_err());
}
