#![forbid(unsafe_code)]

use meanwhile_model::{Decimal40, ErrorCode};
use num_bigint::BigInt;

fn decimal(text: &str) -> Decimal40 {
    text.parse().unwrap()
}

#[test]
fn parsing_normalizes_signed_zero_exponents_and_redundant_digits() {
    for (text, coeff, scale) in [
        ("0", 0, 0),
        ("-000.0e100", 0, 0),
        ("+.12500", 125, -3),
        ("1200.", 12, 2),
        ("-001.0200E+01", -102, -1),
        ("17e-7", 17, -7),
        ("1.0e-2147483648", 1, i32::MIN),
        ("0.1e2147483648", 1, i32::MAX),
    ] {
        let actual = decimal(text);
        assert_eq!(
            (actual.coeff, actual.scale),
            (BigInt::from(coeff), scale),
            "{text}"
        );
    }
}

#[test]
fn invalid_syntax_and_unrepresentable_scales_are_schema_errors() {
    for text in [
        "",
        ".",
        "-",
        "+.",
        " 1",
        "1 ",
        "--1",
        "1_0",
        "1..0",
        "e3",
        "e",
        "1e",
        "1e+",
        "0e1e2",
        "NaN",
        "Infinity",
        "0x1",
        "１",
        "1e2147483648",
        "10e2147483647",
        "1e-2147483649",
        "1.1e-9223372036854775808",
        "1e9223372036854775808",
    ] {
        assert_eq!(
            text.parse::<Decimal40>().unwrap_err().code,
            ErrorCode::SchemaInvalid,
            "{text}"
        );
    }
    assert!(Decimal40::new(10.into(), i32::MAX).is_err());
}

#[test]
fn single_half_even_rounding_at_the_fortieth_significant_digit() {
    for sign in ["", "-"] {
        let prefix = format!("{sign}{}", "1".repeat(39));
        for (tail, rounded) in [
            ("249999", 2),
            ("250000", 2),
            ("250001", 3),
            ("350000", 4),
            ("360000", 4),
        ] {
            let digits = format!("{prefix}{tail}");
            let d = Decimal40::new(digits.parse().unwrap(), -5).unwrap();
            assert_eq!(d, decimal(&format!("{digits}e-5")));
            assert_eq!(d.scale, 0);
            assert_eq!(d.coeff.to_string(), format!("{prefix}{rounded}"));
        }
        let nines = format!("{sign}{}5", "9".repeat(40));
        assert_eq!(decimal(&nines), decimal(&format!("{sign}1e41")));
        assert!(Decimal40::new(nines.parse().unwrap(), i32::MAX - 40).is_err());
    }
}

#[test]
fn numeric_order_handles_extreme_scales_and_noncanonical_public_fields() {
    let ordered = [
        "-1e2147483647",
        "-121",
        "-120.001",
        "-120",
        "-1",
        "-1e-2147483648",
        "0",
        "1e-2147483648",
        "0.99",
        "1",
        "1.002",
        "1.02",
        "1e2147483647",
    ]
    .map(decimal);
    for (i, a) in ordered.iter().enumerate() {
        for (j, b) in ordered.iter().enumerate() {
            assert_eq!(a.cmp(b), i.cmp(&j));
        }
    }
    assert_eq!(
        Decimal40 {
            coeff: 1000.into(),
            scale: -3
        },
        decimal("1")
    );
    assert_eq!(
        Decimal40 {
            coeff: 0.into(),
            scale: i32::MAX
        },
        decimal("0")
    );
}

#[test]
fn numeric_order_matches_independent_exact_common_scale_comparison() {
    let mut cases = Vec::new();
    for coeff in [-101, -100, -99, -10, -1, 0, 1, 9, 10, 11, 100, 101] {
        for scale in -6..=6 {
            let d = Decimal40::new(coeff.into(), scale).unwrap();
            let exact = i128::from(coeff) * 10i128.pow((scale + 6) as u32);
            cases.push((d, exact));
        }
    }
    for (a, x) in &cases {
        for (b, y) in &cases {
            assert_eq!(a.cmp(b), x.cmp(y));
            assert_eq!(a == b, x == y);
        }
    }
}
