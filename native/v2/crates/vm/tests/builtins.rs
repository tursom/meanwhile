#![forbid(unsafe_code)]

mod common;
use common::run;
use meanwhile_blueprint::{
    ExprOp::*,
    MathFn::{self, *},
    PureBuiltin::{self, *},
    Reg,
};
use meanwhile_model::{
    ErrorCode, FiniteF64, KernelError,
    Value::{self, *},
};
use num_rational::BigRational;
use std::f64::consts;

fn call(builtin: PureBuiltin, args: Vec<Value>) -> Result<Value, KernelError> {
    let regs: Vec<_> = (0..args.len() as u8).map(Reg).collect();
    let mut ops: Vec<_> = regs
        .iter()
        .copied()
        .zip(args)
        .map(|(r, v)| LoadConst(r, v))
        .collect();
    ops.push(CallBuiltin(Reg(0), builtin, regs));
    ops.push(Return(Reg(0)));
    run(ops)
}

fn float(n: f64) -> Value {
    Value::Float(FiniteF64::new(n).unwrap())
}

fn floats(f: MathFn, args: &[f64]) -> Result<Value, KernelError> {
    call(Math(f), args.iter().copied().map(float).collect())
}

#[test]
fn scalar_text_is_exact_and_does_not_expand_extreme_decimal_scales() {
    for (input, expected) in [
        (Bool(true), "true"),
        (Int(i64::MIN), "-9223372036854775808"),
        (float(-0.0), "0"),
        (float(1.25), "1.25"),
        (Decimal("-0.0050".parse().unwrap()), "-0.005"),
        (Decimal("12.30".parse().unwrap()), "12.3"),
        (Decimal("1200".parse().unwrap()), "1200"),
        (Decimal("1e-2147483648".parse().unwrap()), "1e-2147483648"),
        (Decimal("1e2147483647".parse().unwrap()), "1e2147483647"),
        (
            Rational(BigRational::new_raw(6.into(), (-9).into())),
            "-2/3",
        ),
        (Rational(BigRational::new(8.into(), 4.into())), "2"),
        (Str("λ\n".into()), "λ\n"),
    ] {
        assert_eq!(call(ToStr, vec![input]), Ok(Str(expected.into())));
    }
    assert!(call(ToStr, vec![Null]).is_err());
    assert!(call(Concat, vec![Str(String::new()), Int(1)]).is_err());
}

#[test]
fn string_operations_charge_each_utf8_result_against_the_request_budget() {
    use meanwhile_model::{BudgetLimit, BudgetMeter};
    use meanwhile_vm::ScalarVm;
    let plan = common::plan(vec![
        LoadConst(Reg(0), Str("猫".into())),
        LoadConst(Reg(1), Int(42)),
        CallBuiltin(Reg(1), ToStr, vec![Reg(1)]),
        CallBuiltin(Reg(0), Concat, vec![Reg(0), Reg(1)]),
        Return(Reg(0)),
    ]);
    let eval = |max_bytes| {
        let mut budget = BudgetMeter::new(BudgetLimit {
            max_bytes,
            ..Default::default()
        });
        ScalarVm::eval(&plan, &common::Context::default(), &mut budget)
    };
    assert_eq!(eval(7), Ok(Str("猫42".into())));
    assert_eq!(eval(6).unwrap_err().code, ErrorCode::BudgetExceeded);
}

#[test]
fn clamp_and_abs_preserve_numeric_domains() {
    for (x, expected) in [(-7, 1), (2, 2), (7, 3)] {
        assert_eq!(call(Clamp, vec![Int(x), Int(1), Int(3)]), Ok(Int(expected)));
        assert_eq!(
            call(Clamp, vec![float(x as f64), float(1.0), float(3.0)]),
            Ok(float(expected as f64))
        );
    }
    let decimal = |s: &str| Decimal(s.parse().unwrap());
    let ratio = |n: i32| Rational(BigRational::new(n.into(), 3.into()));
    assert_eq!(
        call(Clamp, vec![ratio(-1), ratio(0), ratio(1)]),
        Ok(ratio(0))
    );
    assert_eq!(call(Abs, vec![Int(-7)]), Ok(Int(7)));
    assert_eq!(call(Abs, vec![float(-0.125)]), Ok(float(0.125)));
    assert_eq!(call(Abs, vec![decimal("-0.010")]), Ok(decimal("0.01")));
    assert_eq!(call(Abs, vec![ratio(-7)]), Ok(ratio(7)));
}

#[test]
fn min_max_and_sign_cover_each_numeric_domain() {
    let decimal = |s: &str| Decimal(s.parse().unwrap());
    let ratio = |n: i32| Rational(BigRational::new(n.into(), 3.into()));
    for [lo, zero, hi] in [
        [Int(i64::MIN), Int(0), Int(1)],
        [float(-0.25), float(-0.0), float(f64::from_bits(1))],
        [decimal("-1e-500"), decimal("0"), decimal("1e-500")],
        [ratio(-1), ratio(0), ratio(2)],
    ] {
        for args in [vec![lo.clone(), hi.clone()], vec![hi.clone(), lo.clone()]] {
            assert_eq!(call(Math(Min), args.clone()), Ok(lo.clone()));
            assert_eq!(call(Math(Max), args), Ok(hi.clone()));
        }
        for (x, sign) in [(lo, -1), (zero, 0), (hi, 1)] {
            assert_eq!(call(Math(Sign), vec![x]), Ok(Int(sign)));
        }
    }
}

#[test]
fn float_conversions_round_before_strict_i64_range_check() {
    assert_eq!(call(Math(MathFn::Float), vec![Int(-42)]), Ok(float(-42.0)));
    for (op, expected) in [
        (FloorInt, -3),
        (CeilInt, -2),
        (RoundInt, -3),
        (TruncInt, -2),
    ] {
        assert_eq!(floats(op, &[-2.5]), Ok(Int(expected)));
        let upper = -(i64::MIN as f64);
        assert_eq!(floats(op, &[-upper]), Ok(Int(i64::MIN)));
        assert_eq!(floats(op, &[upper - 1024.0]), Ok(Int(i64::MAX - 1023)));
        for x in [upper, -upper - 2048.0, f64::MAX] {
            assert_eq!(floats(op, &[x]).unwrap_err().code, ErrorCode::SchemaInvalid);
        }
    }
    assert_eq!(floats(RoundInt, &[2.5]), Ok(Int(3)));
    assert_eq!(floats(TruncInt, &[2.9]), Ok(Int(2)));
}

#[test]
fn integer_roots_gcd_and_lcm_handle_zero_and_minimum_magnitudes() {
    for (x, root) in [(0, 0), (15, 3), (16, 4), (i64::MAX, 3_037_000_499)] {
        assert_eq!(call(Math(Isqrt), vec![Int(x)]), Ok(Int(root)));
    }
    for (x, y, gcd, lcm) in [
        (-18, -12, 6, 36),
        (12, -18, 6, 36),
        (0, 0, 0, 0),
        (0, -7, 7, 0),
        (i64::MAX, i64::MAX, i64::MAX, i64::MAX),
    ] {
        assert_eq!(call(Math(Gcd), vec![Int(x), Int(y)]), Ok(Int(gcd)));
        assert_eq!(call(Math(Lcm), vec![Int(x), Int(y)]), Ok(Int(lcm)));
    }
    assert_eq!(call(Math(Gcd), vec![Int(i64::MIN), Int(6)]), Ok(Int(2)));
    assert_eq!(call(Math(Lcm), vec![Int(i64::MIN), Int(0)]), Ok(Int(0)));
}

#[test]
fn division_rounds_signed_remainders_and_checks_only_the_final_quotient() {
    for (n, d, floor, ceil, round) in [
        (5, 2, 2, 3, 3),
        (-5, 2, -3, -2, -3),
        (1, -2, -1, 0, -1),
        (-1, -2, 0, 1, 1),
        (-7, 3, -3, -2, -2),
        (5, -3, -2, -1, -2),
        (i64::MIN, i64::MIN, 1, 1, 1),
        (i64::MIN / 2, i64::MIN, 0, 1, 1),
        (i64::MAX / 2, i64::MAX, 0, 1, 0),
    ] {
        for (op, expected) in [(FloorDiv, floor), (CeilDiv, ceil), (RoundDiv, round)] {
            assert_eq!(call(Math(op), vec![Int(n), Int(d)]), Ok(Int(expected)));
        }
    }
    for (x, y, z, expected) in [
        (-7, 5, 2, -17),
        (i64::MAX, i64::MAX, i64::MAX, i64::MAX),
        (i64::MIN, i64::MIN, i64::MIN, i64::MIN),
    ] {
        assert_eq!(
            call(Math(MulDiv), vec![Int(x), Int(y), Int(z)]),
            Ok(Int(expected))
        );
    }
    for op in [FloorDiv, CeilDiv, RoundDiv, MulDiv] {
        for d in [0, -1] {
            let mut args = vec![Int(i64::MIN)];
            if matches!(op, MulDiv) {
                args.push(Int(1));
            }
            args.push(Int(d));
            assert_eq!(
                call(Math(op), args).unwrap_err().code,
                ErrorCode::SchemaInvalid
            );
        }
    }
}

#[test]
fn float_functions_and_constants() {
    use consts::{FRAC_PI_2, FRAC_PI_3, FRAC_PI_4, FRAC_PI_6, LN_10, LN_2, PI, SQRT_2, TAU};
    for (op, value) in [
        (Pi, PI),
        (E, consts::E),
        (Tau, TAU),
        (Sqrt2, SQRT_2),
        (Ln2, LN_2),
        (Ln10, LN_10),
    ] {
        assert_eq!(floats(op, &[]), Ok(float(value)));
    }
    for (op, x, expected) in [
        (Sqrt, 2.0, SQRT_2),
        (Cbrt, -8.0, -2.0),
        (Exp, 1.0, consts::E),
        (Exp2, -3.0, 0.125),
        (Expm1, 1e-18, 1e-18),
        (Log, 2.0, LN_2),
        (Log2, 8.0, 3.0),
        (Log10, 100.0, 2.0),
        (Log1p, 1e-18, 1e-18),
        (Sin, FRAC_PI_6, 0.5),
        (Cos, FRAC_PI_3, 0.5),
        (Tan, FRAC_PI_4, 1.0),
        (Asin, 0.5, FRAC_PI_6),
        (Acos, 0.5, FRAC_PI_3),
        (Atan, -1.0, -FRAC_PI_4),
        (Sinh, LN_2, 0.75),
        (Cosh, LN_2, 1.25),
        (Tanh, LN_2, 0.6),
        (Floor, -1.2, -2.0),
        (Ceil, 1.2, 2.0),
        (Round, -2.5, -3.0),
        (Round, 2.5, 3.0),
        (Trunc, -1.9, -1.0),
    ] {
        let Value::Float(result) = floats(op, &[x]).unwrap() else {
            panic!("{op:?} must return a float");
        };
        assert!(
            (result.get() - expected).abs() <= 4.0 * f64::EPSILON * expected.abs(),
            "{op:?}: {result:?}"
        );
    }
    assert_eq!(floats(Pow, &[-2.0, 3.0]), Ok(float(-8.0)));
    assert_eq!(floats(Atan2, &[1.0, 0.0]), Ok(float(FRAC_PI_2)));
    assert_eq!(floats(Hypot, &[3.0, 4.0]), Ok(float(5.0)));
}

#[test]
fn is_close_is_symmetric_inclusive_and_safe_at_extreme_magnitudes() {
    for (x, y, rel, abs, expected) in [
        (1.0, 1.0, 0.0, 0.0, true),
        (1.0, 0.75, 0.25, 0.0, true),
        (1.0, 0.75, 0.2, 0.2, false),
        (0.0, 0.25, 0.0, 0.25, true),
        (f64::MAX, -f64::MAX, 1.5, f64::MAX, false),
        (f64::MAX, -f64::MAX, 2.0, 0.0, true),
    ] {
        assert_eq!(floats(IsClose, &[x, y, rel, abs]), Ok(Bool(expected)));
        assert_eq!(floats(IsClose, &[y, x, rel, abs]), Ok(Bool(expected)));
    }
}

#[test]
fn invalid_math_domains_and_overflows_are_structured_errors() {
    for (op, args) in [
        (Sqrt, vec![-1.0]),
        (Log, vec![0.0]),
        (Log2, vec![-1.0]),
        (Log10, vec![0.0]),
        (Log1p, vec![-1.0]),
        (Asin, vec![1.1]),
        (Acos, vec![-1.1]),
        (Pow, vec![-2.0, 0.5]),
        (Pow, vec![0.0, -1.0]),
        (Pow, vec![2.0, 1024.0]),
        (Hypot, vec![f64::MAX, f64::MAX]),
        (Exp, vec![1000.0]),
        (Exp2, vec![1024.0]),
        (Expm1, vec![1000.0]),
        (Sinh, vec![-1000.0]),
        (Cosh, vec![1000.0]),
        (IsClose, vec![1.0, 1.0, -0.1, 0.0]),
        (IsClose, vec![1.0, 1.0, 0.0, -0.1]),
    ] {
        assert_eq!(
            floats(op, &args).unwrap_err().code,
            ErrorCode::SchemaInvalid,
            "{op:?}"
        );
    }
    for (op, args) in [
        (Isqrt, vec![Int(-1)]),
        (Gcd, vec![Int(i64::MIN), Int(0)]),
        (Lcm, vec![Int(i64::MIN), Int(1)]),
        (Lcm, vec![Int(i64::MAX), Int(2)]),
        (MulDiv, vec![Int(i64::MAX), Int(i64::MAX), Int(1)]),
    ] {
        assert_eq!(
            call(Math(op), args).unwrap_err().code,
            ErrorCode::SchemaInvalid
        );
    }
}

#[test]
fn optional_reductions_skip_null_and_keep_zero_and_false() {
    let args = vec![Null, Int(0), Null, Int(-3), Int(8)];
    assert_eq!(call(Coalesce, args.clone()), Ok(Int(0)));
    assert_eq!(call(MinNonNull, args.clone()), Ok(Int(-3)));
    assert_eq!(call(MaxNonNull, args), Ok(Int(8)));
    assert_eq!(
        call(Coalesce, vec![Null, Bool(false), Bool(true)]),
        Ok(Bool(false))
    );
    for f in [MinNonNull, MaxNonNull, Coalesce] {
        assert_eq!(call(f, vec![Null, Null]), Ok(Null));
    }
}

#[test]
fn unicode_strings_lists_and_map_keys() {
    let s = Str("a🌐é".into());
    assert_eq!(call(Len, vec![s.clone()]), Ok(Int(3)));
    assert_eq!(
        call(Contains, vec![s.clone(), Str("🌐".into())]),
        Ok(Bool(true))
    );
    assert_eq!(
        call(StartsWith, vec![s.clone(), Str("🌐".into())]),
        Ok(Bool(false))
    );
    assert_eq!(call(StartsWith, vec![s, Str("a🌐".into())]), Ok(Bool(true)));
    let list = List(vec![Int(1), Null]);
    assert_eq!(call(Len, vec![list.clone()]), Ok(Int(2)));
    assert_eq!(call(Contains, vec![list, Null]), Ok(Bool(true)));
    let map = Map([("k".into(), Int(7))].into());
    assert_eq!(call(Len, vec![map.clone()]), Ok(Int(1)));
    assert_eq!(call(Contains, vec![map, Str("k".into())]), Ok(Bool(true)));
}

#[test]
fn rank_fusion_uses_first_occurrence_per_list_and_deterministic_ties() {
    let a = List(vec![Int(3), Int(2), Int(3)]);
    let b = List(vec![Int(1), Int(2)]);
    let ranked = List(vec![Int(2), Int(1), Int(3)]);
    assert_eq!(
        call(MergeRankRrf, vec![a.clone(), b.clone()]),
        Ok(ranked.clone())
    );
    assert_eq!(call(MergeRankRrf, vec![b, a]), Ok(ranked));
    assert_eq!(call(MergeRankRrf, vec![List(vec![])]), Ok(List(vec![])));
}

#[test]
fn builtin_type_arity_range_and_register_errors() {
    for f in [
        Clamp,
        MinNonNull,
        MaxNonNull,
        Abs,
        Coalesce,
        Len,
        Contains,
        StartsWith,
        MergeRankRrf,
    ] {
        assert_eq!(call(f, vec![]).unwrap_err().code, ErrorCode::SchemaInvalid);
    }
    for (f, args) in [
        (Abs, vec![Int(i64::MIN)]),
        (Abs, vec![Bool(false)]),
        (Len, vec![Null]),
        (Clamp, vec![Int(0), Int(2), Int(1)]),
        (Clamp, vec![float(0.0), float(2.0), float(1.0)]),
        (Clamp, vec![float(0.0), Int(0), Int(1)]),
        (Math(MathFn::Float), vec![float(1.0)]),
        (Math(RoundInt), vec![Int(1)]),
        (Math(Min), vec![Int(0), float(0.0)]),
        (Math(Max), vec![Bool(false), Bool(true)]),
        (Math(Sign), vec![Null]),
        (Math(Sqrt), vec![Int(4)]),
        (Math(Pi), vec![Int(1)]),
        (Math(IsClose), vec![float(1.0); 3]),
        (Clamp, vec![Bool(true), Bool(false), Bool(true)]),
        (Clamp, vec![Null, Int(0), Int(2)]),
        (MaxNonNull, vec![Int(0), Bool(false)]),
        (MergeRankRrf, vec![Int(1)]),
        (Contains, vec![Str("a".into()), Int(0)]),
    ] {
        assert_eq!(call(f, args).unwrap_err().code, ErrorCode::SchemaInvalid);
    }
    assert!(run(vec![
        CallBuiltin(Reg(0), Len, vec![Reg(64)]),
        Return(Reg(0))
    ])
    .is_err());
}
