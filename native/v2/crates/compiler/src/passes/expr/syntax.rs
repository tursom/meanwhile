use super::*;

pub(super) const MAX_DEPTH: usize = 64;
pub(super) const NOT_POWER: u8 = 3;
pub(super) const NEG_POWER: u8 = 7;

pub(in crate::passes) fn tokens(mut input: &str) -> Parsed<Vec<&str>> {
    let mut result = vec![];
    while !input.is_empty() {
        input = input.trim_start();
        let Some(&first) = input.as_bytes().first() else {
            break;
        };
        let len = match first {
            b'\'' | b'"' => {
                let mut escaped = false;
                let mut end = None;
                for (i, b) in input.bytes().enumerate().skip(1) {
                    if escaped {
                        escaped = false;
                    } else if b == b'\\' {
                        escaped = true;
                    } else if b == first {
                        end = Some(i + 1);
                        break;
                    }
                }
                end.ok_or_else(|| bad("unterminated string"))?
            }
            b'0'..=b'9' => mw::number_len(input),
            _ if input.starts_with(identifier_start) => input
                .chars()
                .take_while(|&c| c == '.' || identifier_continue(c))
                .map(char::len_utf8)
                .sum(),
            b'=' | b'!' | b'<' | b'>' if input.as_bytes().get(1) == Some(&b'=') => 2,
            b'+' | b'-' | b'*' | b'/' | b'%' | b'<' | b'>' | b'(' | b')' | b',' => 1,
            _ => return Err(bad("invalid token or floating point literal")),
        };
        result.push(&input[..len]);
        if result.len() > u16::MAX as usize {
            return Err(exhausted().into());
        }
        input = &input[len..];
    }
    Ok(result)
}

pub(super) fn float_literal(token: &str) -> Parsed<FiniteF64> {
    token
        .parse()
        .ok()
        .and_then(FiniteF64::new)
        .ok_or_else(|| bad("expected a finite float"))
}

pub(super) fn string(token: &str) -> Parsed<String> {
    if !token.starts_with(['\'', '"']) {
        return Err(bad("expected quoted string"));
    }
    let mut out = String::new();
    let mut chars = token[1..token.len() - 1].chars();
    while let Some(ch) = chars.next() {
        if ch == '\\' {
            out.push(match chars.next() {
                Some(q @ ('\'' | '"' | '\\')) => q,
                Some('n') => '\n',
                Some('t') => '\t',
                Some('r') => '\r',
                _ => return Err(bad("invalid string escape")),
            });
        } else {
            out.push(ch);
        }
    }
    Ok(out)
}

pub(super) fn precedence(op: &str) -> u8 {
    match op {
        "or" => 1,
        "and" => 2,
        "==" | "!=" | "<" | "<=" | ">" | ">=" => 4,
        "+" | "-" => 5,
        "*" | "/" | "%" => 6,
        _ => 0,
    }
}

fn equality(left: &Ty, right: &Ty, enums: &EnumTable) -> Parsed<()> {
    match (left.required(), right.required()) {
        // The source field will be checked again with the old schema bound.
        (Ty::UnboundOld, _) | (_, Ty::UnboundOld) => Ok(()),
        // Either side can supply context, but neither another shorthand nor
        // null identifies an enum. A nullable expression still has a domain.
        (symbol @ Ty::EnumSymbols(_), other) | (other, symbol @ Ty::EnumSymbols(_)) => {
            if !matches!(other, Ty::Enum(_)) {
                return Err(bad("cannot infer enum type in comparison"));
            }
            Ok(other.expect_in(symbol, enums)?)
        }
        (Ty::Literals(_), Ty::Literals(_)) | (Ty::Null, _) | (_, Ty::Null) => Ok(()),
        _ if left.accepts(right, enums) || right.accepts(left, enums) => Ok(()),
        _ => Err(bad("incompatible equality operands")),
    }
}

pub(super) fn binary(
    op: &str,
    a: Reg,
    b: Reg,
    left: Ty,
    right: Ty,
    enums: &EnumTable,
) -> Parsed<(ExprOp, Ty)> {
    use ExprOp::*;
    if matches!(op, "==" | "!=") {
        equality(&left, &right, enums)?;
        let inst = if op == "==" { Eq } else { Ne };
        return Ok((inst(a, a, b), Ty::Bool));
    }
    // A known operand fixes the domain of an as-yet unbound source field.
    let (left, right) = match (left, right) {
        (Ty::UnboundOld, t) | (t, Ty::UnboundOld) => (t.clone(), t),
        pair => pair,
    };
    let strings = Ty::Str.accepts(&left, enums) && Ty::Str.accepts(&right, enums);
    if op == "+" && strings {
        return Ok((CallBuiltin(a, PureBuiltin::Concat, vec![a, b]), Ty::Str));
    }
    if !(left == right && (left.numeric() || left == Ty::UnboundOld)
        || precedence(op) == 4 && strings)
    {
        return Err(bad(format!("invalid operands {left:?} {op} {right:?}")));
    }
    let inst = match op {
        "+" => Add,
        "-" => Sub,
        "*" => Mul,
        "/" => Div,
        "%" => Mod,
        "<" => Lt,
        "<=" => Le,
        ">" => Gt,
        ">=" => Ge,
        _ => return Err(bad("unknown operator")),
    };
    Ok((
        inst(a, a, b),
        if precedence(op) == 4 { Ty::Bool } else { left },
    ))
}

pub(super) fn join(a: &Ty, b: &Ty, enums: &EnumTable) -> Parsed<Ty> {
    if a == &Ty::UnboundOld || b == &Ty::UnboundOld {
        Ok(Ty::UnboundOld)
    } else if matches!(a, Ty::Optional(_)) && !matches!(b, Ty::Null)
        || matches!(b, Ty::Optional(_)) && !matches!(a, Ty::Null)
    {
        Ok(Ty::Optional(Box::new(join(
            a.required(),
            b.required(),
            enums,
        )?)))
    } else if let (Ty::Literals(left), Ty::Literals(right)) = (a, b) {
        let literals = Ty::Literals(Arc::new(left.union(right).cloned().collect()));
        Ok(literals)
    } else if let (Ty::EnumSymbols(left), Ty::EnumSymbols(right) | Ty::Literals(right))
    | (Ty::Literals(left), Ty::EnumSymbols(right)) = (a, b)
    {
        Ok(Ty::EnumSymbols(Arc::new(
            left.union(right).cloned().collect(),
        )))
    } else if a.accepts(b, enums) {
        Ok(a.clone())
    } else if b.accepts(a, enums) {
        Ok(b.clone())
    } else if *a == Ty::Null || *b == Ty::Null {
        Ok(Ty::Optional(Box::new(
            if *a == Ty::Null { b } else { a }.clone(),
        )))
    } else {
        Err(bad(format!("incompatible types {a:?} and {b:?}")))
    }
}

pub(super) fn native_type(name: &str, sig: &NativeSignature, args: &[Ty]) -> Parsed<Ty> {
    if args.len() != sig.params.len() {
        return Err(bad(format!(
            "{name} expects {} arguments",
            sig.params.len()
        )));
    }
    let number = args.first().filter(|ty| ty.numeric());
    let resolve = |ty: &str| -> Parsed<Ty> {
        if ty == "number" {
            number
                .cloned()
                .ok_or_else(|| bad(format!("{name} expects numeric arguments")))
        } else {
            Ok(Ty::parse(ty)?)
        }
    };
    for (expected, arg) in sig.params.iter().zip(args) {
        resolve(expected)?.expect(arg)?;
    }
    resolve(&sig.returns)
}

pub(super) fn builtin(
    name: &str,
    args: &[Ty],
    enums: &EnumTable,
) -> Parsed<Option<(PureBuiltin, Ty)>> {
    use PureBuiltin::*;
    use Ty::*;
    if args.contains(&UnboundOld) {
        let deferred = match (name, args.len()) {
            ("clamp", 3) => Some((Clamp, UnboundOld)),
            ("abs", 1) => Some((Abs, UnboundOld)),
            ("len", 1) => Some((Len, Int)),
            ("contains", 2) => Some((Contains, Bool)),
            ("starts_with", 2) => Some((StartsWith, Bool)),
            _ => None,
        };
        if deferred.is_some() {
            return Ok(deferred);
        }
    }
    Ok(Some(match (name, args) {
        ("float", [Int | UnboundOld]) => (Math(MathFn::Float), Float),
        ("float", _) => return Err(bad("float expects one int")),
        ("str", [x])
            if x.numeric() || matches!(x, Bool | Str | Literals(_) | Enum(_) | UnboundOld) =>
        {
            (ToStr, Str)
        }
        ("str", _) => return Err(bad("str expects one number, bool, str or enum")),
        ("clamp", [a, b, c]) if a.numeric() && a == b && b == c => (Clamp, a.clone()),
        ("abs", [x]) if x.numeric() => (Abs, x.clone()),
        ("len", [Str | Literals(_) | List(_) | Map(_)]) => (Len, Int),
        ("contains", [Map(_), Str | Literals(_)]) => (Contains, Bool),
        ("contains", [Str | Literals(_), Str | Literals(_)]) => (Contains, Bool),
        ("contains", [List(inner), x]) if inner.accepts(x, enums) => (Contains, Bool),
        ("starts_with", [Str | Literals(_), Str | Literals(_)]) => (StartsWith, Bool),
        ("merge_rank_rrf", [x @ List(_), rest @ ..]) if rest.iter().all(|r| r == x) => {
            (MergeRankRrf, x.clone())
        }
        ("coalesce" | "min_non_null" | "max_non_null", [first, rest @ ..]) => {
            let mut ty = rest
                .iter()
                .try_fold(first.clone(), |t, n| join(&t, n, enums))?;
            if args.iter().any(|a| !matches!(a, Null | Optional(_))) {
                ty = ty.required().clone();
            }
            let builtin = match name {
                "coalesce" => Coalesce,
                "min_non_null" => MinNonNull,
                _ => MaxNonNull,
            };
            (builtin, ty)
        }
        (
            "clamp" | "abs" | "len" | "contains" | "starts_with" | "merge_rank_rrf" | "coalesce"
            | "min_non_null" | "max_non_null",
            _,
        ) => return Err(bad(format!("invalid arguments to {name}"))),
        _ => return Ok(None),
    }))
}
