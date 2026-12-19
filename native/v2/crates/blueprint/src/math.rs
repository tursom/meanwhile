//! Closed, versioned registry. Neither the source nor a wire document supplies
//! a host symbol. `number` is a single shared type variable, not a value type.
use super::*;

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct NativeSignature {
    pub params: Vec<String>,
    pub returns: String,
}

impl NativeSignature {
    pub fn resolve(&self, pack: &PackHeader, name: &str) -> Option<PureBuiltin> {
        if pack.id != "std.math" || pack.version != 1 {
            return None;
        }
        let (op, params, returns) = signature(name)?;
        (self.params == params && self.returns == returns).then_some(op)
    }
}

#[derive(Clone, Copy, Debug, Serialize, Deserialize)]
pub enum MathFn {
    Float,
    FloorInt,
    CeilInt,
    RoundInt,
    TruncInt,
    Isqrt,
    Gcd,
    Lcm,
    FloorDiv,
    CeilDiv,
    RoundDiv,
    MulDiv,
    Min,
    Max,
    Sign,
    Sqrt,
    Cbrt,
    Exp,
    Exp2,
    Expm1,
    Log,
    Log2,
    Log10,
    Log1p,
    Sin,
    Cos,
    Tan,
    Asin,
    Acos,
    Atan,
    Sinh,
    Cosh,
    Tanh,
    Floor,
    Ceil,
    Round,
    Trunc,
    Pow,
    Atan2,
    Hypot,
    IsClose,
    Pi,
    E,
    Tau,
    Sqrt2,
    Ln2,
    Ln10,
}

pub fn math_constant(name: &str) -> bool {
    matches!(signature(name), Some((_, [], _)))
}

type Signature = (PureBuiltin, &'static [&'static str], &'static str);

fn signature(name: &str) -> Option<Signature> {
    use MathFn::*;
    use PureBuiltin::Math;
    let sig: Signature = match name {
        "abs" => (PureBuiltin::Abs, &["number"], "number"),
        "clamp" => (PureBuiltin::Clamp, &["number"; 3], "number"),
        "min" => (Math(Min), &["number"; 2], "number"),
        "max" => (Math(Max), &["number"; 2], "number"),
        "sign" => (Math(Sign), &["number"], "int"),
        "isqrt" => (Math(Isqrt), &["int"], "int"),
        "gcd" => (Math(Gcd), &["int"; 2], "int"),
        "lcm" => (Math(Lcm), &["int"; 2], "int"),
        "floor_div" => (Math(FloorDiv), &["int"; 2], "int"),
        "ceil_div" => (Math(CeilDiv), &["int"; 2], "int"),
        "round_div" => (Math(RoundDiv), &["int"; 2], "int"),
        "mul_div" => (Math(MulDiv), &["int"; 3], "int"),
        "floor_int" => (Math(FloorInt), &["float"], "int"),
        "ceil_int" => (Math(CeilInt), &["float"], "int"),
        "round_int" => (Math(RoundInt), &["float"], "int"),
        "trunc_int" => (Math(TruncInt), &["float"], "int"),
        "pow" => (Math(Pow), &["float"; 2], "float"),
        "atan2" => (Math(Atan2), &["float"; 2], "float"),
        "hypot" => (Math(Hypot), &["float"; 2], "float"),
        "is_close" => (Math(IsClose), &["float"; 4], "bool"),
        "PI" => (Math(Pi), &[], "float"),
        "E" => (Math(E), &[], "float"),
        "TAU" => (Math(Tau), &[], "float"),
        "SQRT_2" => (Math(Sqrt2), &[], "float"),
        "LN_2" => (Math(Ln2), &[], "float"),
        "LN_10" => (Math(Ln10), &[], "float"),
        _ => {
            let op = match name {
                "sqrt" => Sqrt,
                "cbrt" => Cbrt,
                "exp" => Exp,
                "exp2" => Exp2,
                "expm1" => Expm1,
                "log" => Log,
                "log2" => Log2,
                "log10" => Log10,
                "log1p" => Log1p,
                "sin" => Sin,
                "cos" => Cos,
                "tan" => Tan,
                "asin" => Asin,
                "acos" => Acos,
                "atan" => Atan,
                "sinh" => Sinh,
                "cosh" => Cosh,
                "tanh" => Tanh,
                "floor" => Floor,
                "ceil" => Ceil,
                "round" => Round,
                "trunc" => Trunc,
                _ => return None,
            };
            (Math(op), &["float"], "float")
        }
    };
    Some(sig)
}
