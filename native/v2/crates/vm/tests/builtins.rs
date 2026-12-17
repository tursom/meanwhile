#![forbid(unsafe_code)]

mod common;
use common::run;
use meanwhile_blueprint::{
    ExprOp::*,
    PureBuiltin::{self, *},
    Reg,
};
use meanwhile_model::{
    ErrorCode, KernelError,
    Value::{self, *},
};
use num_rational::BigRational;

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

#[test]
fn clamp_and_abs_preserve_numeric_domains() {
    for (x, expected) in [(-7, 1), (2, 2), (7, 3)] {
        assert_eq!(call(Clamp, vec![Int(x), Int(1), Int(3)]), Ok(Int(expected)));
    }
    let decimal = |s: &str| Decimal(s.parse().unwrap());
    let ratio = |n: i32| Rational(BigRational::new(n.into(), 3.into()));
    assert_eq!(
        call(Clamp, vec![ratio(-1), ratio(0), ratio(1)]),
        Ok(ratio(0))
    );
    assert_eq!(call(Abs, vec![Int(-7)]), Ok(Int(7)));
    assert_eq!(call(Abs, vec![decimal("-0.010")]), Ok(decimal("0.01")));
    assert_eq!(call(Abs, vec![ratio(-7)]), Ok(ratio(7)));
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
