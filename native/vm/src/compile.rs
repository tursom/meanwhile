use crate::{Instr, Op, Plan, Reg, BAD_CODE, INVALID, LIMIT, MAX_CODE, TYPE};
use serde_json::Value;

// The lowered v8 tree reserves ten JSON levels for its enclosing plan.
const MAX_DEPTH: usize = (48 - 10) / 2;
const CROSS_SCOPE: &str = "E_CROSS_SCOPE_DIRECT_REF: references must be local";

impl Op {
    fn parse(name: &str) -> Result<Self, String> {
        use Op::*;
        Ok(match name {
            "add" => Add,
            "sub" => Sub,
            "mul" => Mul,
            "div" => Div,
            "floor" => Floor,
            "ceil" => Ceil,
            "min" => Min,
            "max" => Max,
            "clamp" => Clamp,
            "lt" => Lt,
            "lte" => Lte,
            "gt" => Gt,
            "gte" => Gte,
            "eq" => Eq,
            "and" => And,
            "or" => Or,
            "not" => Not,
            _ => return Err(format!("{INVALID}: unknown expression operation")),
        })
    }

    fn arity(self) -> usize {
        match self {
            Self::Floor | Self::Ceil | Self::Not => 1,
            Self::Clamp => 3,
            _ => 2,
        }
    }
}

pub(super) fn build(expr: &Value, lazy: bool) -> Result<Plan, String> {
    let mut compiler = Compiler {
        code: Vec::new(),
        lazy,
    };
    compiler.expr(expr, 0)?;
    verify(&mut compiler.code)?;
    Ok(Plan {
        code: compiler.code.into(),
    })
}

struct Compiler {
    code: Vec<Instr>,
    lazy: bool,
}

impl Compiler {
    fn emit(&mut self, instr: Instr) -> Result<Reg, String> {
        let reg = self.code.len();
        if reg >= MAX_CODE {
            return Err(format!("{LIMIT}: instruction/frame limit"));
        }
        self.code.push(instr);
        Ok(reg)
    }

    fn read(&mut self, id: &Value) -> Result<Reg, String> {
        let invalid = || format!("{INVALID}: invalid local ID");
        let name = id.as_str().ok_or_else(invalid)?;
        if name.len() > 64 || name.is_empty() {
            return Err(invalid());
        }
        if name.contains(['/', ':', '.']) {
            return Err(CROSS_SCOPE.into());
        }
        if !name.as_bytes()[0].is_ascii_alphabetic()
            || !name.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_')
        {
            return Err(invalid());
        }
        self.emit(Instr::Read(name.into()))
    }

    fn expr(&mut self, node: &Value, depth: usize) -> Result<Reg, String> {
        if depth > MAX_DEPTH {
            return Err(format!("{LIMIT}: expression tree depth limit"));
        }
        if let Some(n) = node.as_i64() {
            return self.emit(Instr::Int(n));
        }
        if let Some(b) = node.as_bool() {
            return self.emit(Instr::Bool(b));
        }
        let obj = node
            .as_object()
            .ok_or_else(|| format!("{INVALID}: expected expression or signed 64-bit integer"))?;
        for key in [
            "scope",
            "scope_id",
            "origin_cid",
            "source_scope",
            "target_scope",
        ] {
            if obj.contains_key(key) {
                return Err(CROSS_SCOPE.into());
            }
        }
        if obj.len() == 1 {
            if let Some(id) = obj.get("field").or_else(|| obj.get("metric")) {
                return self.read(id);
            }
        }
        let schema = || format!("{INVALID}: unknown or missing expression field");
        let name = node["op"].as_str().ok_or_else(schema)?;
        if name == "delta_since" {
            if obj.len() != 3 || !obj.contains_key("axis") || !obj.contains_key("anchor") {
                return Err(schema());
            }
            let now = self.read(&node["axis"])?;
            let anchor = self.read(&node["anchor"])?;
            return self.emit(Instr::Apply(Op::Delta, [now, anchor, now]));
        }
        if obj.len() != 2 {
            return Err(schema());
        }
        let args = node["args"].as_array().ok_or_else(schema)?;
        let arity = || format!("{INVALID}: wrong arity");
        if self.lazy && name == "choose" {
            if args.len() != 3 {
                return Err(arity());
            }
            return self.branch(&args[0], &args[1], &args[2], depth + 1);
        }
        let op = Op::parse(name)?;
        if args.len() != op.arity() {
            return Err(arity());
        }
        if self.lazy {
            match op {
                Op::And => return self.branch(&args[0], &args[1], &Value::Bool(false), depth + 1),
                Op::Or => return self.branch(&args[0], &Value::Bool(true), &args[1], depth + 1),
                _ => (),
            }
        }
        if op == Op::Clamp
            && !matches!((args[1].as_i64(), args[2].as_i64()), (Some(lo), Some(hi)) if lo <= hi)
        {
            return Err(format!("{TYPE}: invalid clamp range"));
        }
        let first = self.expr(&args[0], depth + 1)?;
        // Fixed-width operand list: unused positions alias the first input.
        let mut regs = [first; 3];
        for i in 1..args.len() {
            regs[i] = self.expr(&args[i], depth + 1)?;
        }
        self.emit(Instr::Apply(op, regs))
    }

    fn branch(
        &mut self,
        cond: &Value,
        left: &Value,
        right: &Value,
        depth: usize,
    ) -> Result<Reg, String> {
        let test = self.expr(cond, depth)?;
        let guard = self.emit(Instr::BranchFalse(test, 0))?;
        let yes = self.expr(left, depth)?;
        let jump = self.emit(Instr::Jump(0))?;
        self.code[guard] = Instr::BranchFalse(test, jump + 1);
        let no = self.expr(right, depth)?;
        self.code[jump] = Instr::Jump(no + 1);
        self.emit(Instr::Select {
            test,
            yes,
            no,
            kind: Kind::Dynamic,
        })
    }
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub(super) enum Kind {
    Bool,
    Number,
    Dynamic,
}

impl Kind {
    fn unify(self, other: Self) -> Result<Self, String> {
        match (self, other) {
            (Self::Dynamic, k) | (k, Self::Dynamic) => Ok(k),
            (a, b) if a == b => Ok(a),
            _ => Err(format!("{TYPE}: incompatible operands")),
        }
    }
}

// Each completed expression occupies a contiguous instruction interval, ending
// in its result register. Only the final Select may join disjoint branch arms.
fn verify(code: &mut [Instr]) -> Result<(), String> {
    use Kind::*;
    use Op::*;
    if code.is_empty() || code.len() > MAX_CODE {
        return Err(BAD_CODE.into());
    }
    let mut spans: Vec<Option<(usize, Kind)>> = Vec::with_capacity(code.len());
    for pc in 0..code.len() {
        let (prior, rest) = code.split_at_mut(pc);
        let operand = |r: Reg| spans.get(r).copied().flatten().ok_or(BAD_CODE);
        let span = match rest[0] {
            Instr::Int(_) => (pc, Number),
            Instr::Bool(_) => (pc, Bool),
            Instr::Read(_) => (pc, Dynamic),
            Instr::Apply(op, regs) => {
                let mut start = pc;
                let mut expect = match op {
                    And | Or | Not => Bool,
                    Eq => Dynamic,
                    _ => Number,
                };
                for &r in regs[..op.arity()].iter().rev() {
                    if start.checked_sub(1) != Some(r) {
                        return Err(BAD_CODE.into());
                    }
                    let (begin, kind) = operand(r)?;
                    start = begin;
                    expect = expect.unify(kind)?;
                }
                if regs[op.arity()..].iter().any(|&r| r != regs[0]) {
                    return Err(BAD_CODE.into());
                }
                let result = match op {
                    Lt | Lte | Gt | Gte | Eq | And | Or | Not => Bool,
                    _ => Number,
                };
                (start, result)
            }
            Instr::BranchFalse(_, _) | Instr::Jump(_) => {
                spans.push(None);
                continue;
            }
            Instr::Select {
                test,
                yes,
                no,
                ref mut kind,
            } => {
                let (start, condition) = operand(test)?;
                let (left, a) = operand(yes)?;
                let (right, b) = operand(no)?;
                if !(test < yes && yes < no && no == pc - 1)
                    || left != test + 2
                    || right != yes + 2
                    || !matches!(prior[test + 1], Instr::BranchFalse(t, dst) if t == test && dst == yes + 2)
                    || !matches!(prior[yes + 1], Instr::Jump(dst) if dst == pc)
                {
                    return Err(BAD_CODE.into());
                }
                Bool.unify(condition)?;
                *kind = a.unify(b)?;
                (start, *kind)
            }
        };
        spans.push(Some(span));
    }
    if !matches!(spans.last(), Some(Some((0, _)))) {
        return Err(BAD_CODE.into());
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use Instr::*;

    #[test]
    fn reject_invalid_code_before_dispatch() {
        assert!(verify(&mut []).is_err());
        assert!(verify(&mut [Int(0), Int(1)]).is_err());
        assert!(verify(&mut [Int(1), Apply(Op::Add, [0, 1, 0])]).is_err());
        assert!(verify(&mut [Jump(1), Apply(Op::Not, [0; 3])]).is_err());
        assert!(verify(&mut [Bool(true), Apply(Op::Floor, [0; 3])]).is_err());
        let mut code = [
            Bool(true),
            BranchFalse(0, 4),
            Int(2),
            Jump(5),
            Int(3),
            Select {
                test: 0,
                yes: 2,
                no: 4,
                kind: Kind::Dynamic,
            },
        ];
        verify(&mut code).unwrap();
        for target in [0, 3, 5, usize::MAX] {
            code[1] = BranchFalse(0, target);
            assert!(verify(&mut code).is_err());
        }
        code[1] = BranchFalse(0, 4);
        code[3] = Jump(1);
        assert!(verify(&mut code).is_err());
    }
}
