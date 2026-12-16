//! Transform formulas. The host links local names and checks static types;
//! only decimal text, i64s and the bounded syntax tree cross the boundary.
mod decimal;
mod transcendental;

use decimal::Dec;
use num_traits::Zero;
use serde_json::{json, Value};
use std::collections::BTreeMap;

type Result<T> = std::result::Result<T, &'static str>;
type Env = BTreeMap<String, Scalar>;
const INVALID: &str = "公式运算超界或无定义";
const NONFINITE: &str = "公式未得到有限数";
const ANGLE: &str = "三角函数角度超出范围";
const INPUT: &str = "公式输入超出范围";
const WRITE: &str = "公式写入需要有符号 64 位整数，请显式舍入";
const TYPE: &str = "公式的布尔与数值操作数不匹配";

#[derive(Clone)]
enum Scalar {
    Bool(bool),
    Num(Dec),
    Infinity(bool), // negative
    Nan(String),
}

impl Scalar {
    fn parse(value: &Value, wire: bool) -> Result<Self> {
        if let Some(n) = value.as_i64() {
            return Ok(Self::Num(Dec::int(n)));
        }
        let text = value.as_str().ok_or(INPUT)?;
        if text.len() > if wire { 64 } else { 40 } {
            return Err(INPUT);
        }
        let text = text.trim().replace('_', "").to_ascii_lowercase();
        let unsigned = text.strip_prefix(['-', '+']).unwrap_or(&text);
        if matches!(unsigned, "inf" | "infinity") {
            return Ok(Self::Infinity(text.starts_with('-')));
        }
        for (prefix, label) in [("nan", "NaN"), ("snan", "sNaN")] {
            if let Some(payload) = unsigned.strip_prefix(prefix) {
                if !payload.bytes().all(|b| b.is_ascii_digit()) {
                    return Err("ConversionSyntax");
                }
                let sign = if text.starts_with('-') { "-" } else { "" };
                return Ok(Self::Nan(format!(
                    "{sign}{label}{}",
                    payload.trim_start_matches('0')
                )));
            }
        }
        Dec::parse(&text).map(Self::Num)
    }

    fn wire(&self) -> String {
        match self {
            Self::Num(v) => v.wire(),
            Self::Infinity(true) => "-Infinity".into(),
            Self::Infinity(false) => "Infinity".into(),
            Self::Nan(s) => s.clone(),
            Self::Bool(_) => unreachable!("only numeric locals"),
        }
    }

    fn capture(&self) -> Result<String> {
        match self {
            Self::Num(v) => v.capture(),
            Self::Bool(_) => Err(TYPE),
            Self::Nan(s) if s.contains('s') => Err("InvalidOperation"),
            Self::Nan(s) => {
                let (sign, digits) = s.split_once("NaN").expect("canonical NaN");
                let payload = &digits[digits.len().saturating_sub(24)..];
                Ok(format!("{sign}NaN{}", payload.trim_start_matches('0')))
            }
            _ => Ok(self.wire()),
        }
    }

    fn boolean(&self) -> Result<bool> {
        match self {
            Self::Bool(b) => Ok(*b),
            _ => Err(TYPE),
        }
    }

    fn unary(self, op: &str) -> Result<Self> {
        let x = match self {
            Self::Num(v) => v,
            Self::Bool(_) => return Err(TYPE),
            Self::Nan(s) => {
                return Err(if s.contains('s') || matches!(op, "sin" | "cos") {
                    INVALID
                } else {
                    NONFINITE
                })
            }
            Self::Infinity(negative) => {
                return match op {
                    "sin" | "cos" => Err(ANGLE),
                    "sqrt" | "ln" if negative => Err(INVALID),
                    "exp" if negative => Ok(Self::Num(Dec::int(0))),
                    _ => Err(NONFINITE),
                }
            }
        };
        Ok(Self::Num(match op {
            "abs" => x.abs()?,
            "sqrt" => x.sqrt()?,
            "exp" => x.exp()?,
            "ln" => x.ln()?,
            "sin" | "cos" => x.trig(op == "cos")?,
            "round" | "ceil" | "floor" => x.integral(op),
            _ => return Err(TYPE),
        }))
    }

    fn binary(self, op: &str, rhs: Self) -> Result<Self> {
        use std::cmp::Ordering::{Greater, Less};
        use Scalar::*;
        let order = match (&self, &rhs) {
            (Bool(_), _) | (_, Bool(_)) => return Err(TYPE),
            (Nan(s), _) | (_, Nan(s)) if s.contains('s') => return Err(INVALID),
            (Nan(_), _) | (_, Nan(_)) => {
                return match op {
                    "eq" => Ok(Bool(false)),
                    "add" | "sub" | "mul" | "div" => Err(NONFINITE),
                    _ => Err(INVALID),
                }
            }
            (Num(a), Num(b)) => match op {
                "add" => return a.add(b).map(Num),
                "sub" => return a.add(&b.neg()).map(Num),
                "mul" => return a.mul(b).map(Num),
                "div" => return a.div(b).map(Num),
                _ => a.cmp(b),
            },
            (Infinity(a), Infinity(b)) => b.cmp(a),
            (Infinity(true), _) | (_, Infinity(false)) => Less,
            _ => Greater,
        };
        match op {
            "lt" => Ok(Bool(order.is_lt())),
            "lte" => Ok(Bool(order.is_le())),
            "gt" => Ok(Bool(order.is_gt())),
            "gte" => Ok(Bool(order.is_ge())),
            "eq" => Ok(Bool(order.is_eq())),
            "min" | "max" => {
                let selected = if (op == "min" && order.is_gt()) || (op == "max" && order.is_lt()) {
                    rhs
                } else {
                    self
                };
                if matches!(selected, Num(_)) {
                    Ok(selected)
                } else {
                    Err(NONFINITE)
                }
            }
            "div" if matches!(self, Num(_)) => Ok(Num(Dec::int(0))),
            "div" if matches!(rhs, Infinity(_)) => Err(INVALID),
            "mul"
                if [&self, &rhs]
                    .iter()
                    .any(|v| matches!(v, Num(x) if x.coef.is_zero())) =>
            {
                Err(INVALID)
            }
            "add" | "sub" if matches!((&self, &rhs), (Infinity(a), Infinity(b)) if (a == b) == (op == "sub")) => {
                Err(INVALID)
            }
            "add" | "sub" | "mul" | "div" => Err(NONFINITE),
            _ => Err(TYPE),
        }
    }
}

fn eval(tree: &Value, env: &Env, depth: usize) -> Result<Scalar> {
    if depth > 24 {
        return Err("公式嵌套过深");
    }
    if let Some(b) = tree.as_bool() {
        return Ok(Scalar::Bool(b));
    }
    if let Some(n) = tree.as_i64() {
        return Ok(Scalar::Num(Dec::int(n)));
    }
    if let Some(key) = tree["field"].as_str() {
        return env.get(key).cloned().ok_or(INPUT);
    }
    let op = tree["op"].as_str().ok_or(TYPE)?;
    let args = tree["args"].as_array().ok_or(TYPE)?;
    let get = |arg| eval(arg, env, depth + 1);
    match (op, args.as_slice()) {
        ("choose", [cond, yes, no]) => get(if get(cond)?.boolean()? { yes } else { no }),
        ("and", [a, b]) => Ok(Scalar::Bool(get(a)?.boolean()? && get(b)?.boolean()?)),
        ("or", [a, b]) => Ok(Scalar::Bool(get(a)?.boolean()? || get(b)?.boolean()?)),
        ("not", [a]) => Ok(Scalar::Bool(!get(a)?.boolean()?)),
        (_, [a]) => get(a)?.unary(op),
        (_, [a, b]) => get(a)?.binary(op, get(b)?),
        _ => Err(TYPE),
    }
}

fn execute(input: &Value) -> Result<Value> {
    let write = input.get("write");
    let mut env = Env::new();
    for (key, value) in input["values"].as_object().ok_or(INPUT)? {
        env.insert(key.clone(), Scalar::parse(value, write.is_some())?);
    }
    env.insert("pi".into(), Scalar::Num(Dec::pi()));
    if let Some(tree) = write {
        env.insert("current".into(), Scalar::parse(&input["current"], false)?);
        return match eval(tree, &env, 0)? {
            Scalar::Num(n) => n.write().map(Value::from),
            Scalar::Nan(s) if s.contains('s') => Err("InvalidOperation"),
            _ => Err(WRITE),
        };
    }
    let mut captured = BTreeMap::new();
    for step in input["steps"].as_array().ok_or(TYPE)? {
        let [name, tree] = step.as_array().ok_or(TYPE)?.as_slice() else {
            return Err(TYPE);
        };
        let result = eval(tree, &env, 0)?;
        if name.is_null() {
            if !result.boolean()? {
                return Err("公式前置条件不成立");
            }
        } else {
            let key = name.as_str().ok_or(TYPE)?;
            captured.insert(key, result.capture()?);
            env.insert(key.into(), result);
        }
    }
    let values: BTreeMap<_, _> = env.into_iter().map(|(k, v)| (k, v.wire())).collect();
    Ok(json!({"values": values, "captured": captured}))
}

pub fn run(input: &Value) -> std::result::Result<Value, String> {
    execute(input).map_err(str::to_owned)
}
