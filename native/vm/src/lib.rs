#![doc = include_str!("../README.md")]
#![forbid(unsafe_code)]

mod compile;
mod scalar;

use compile::Kind;
use scalar::Scalar;
use serde_json::Value;
use std::sync::Arc;

const MAX_CODE: usize = 1024;
const INVALID: &str = "E_INVALID_SCHEMA";
const TYPE: &str = "E_TYPE_MISMATCH";
const LIMIT: &str = "E_BUDGET_EXCEEDED";
const BAD_CODE: &str = "E_INTEGRITY: invalid register program";

type Reg = usize;

#[derive(Clone, Copy, Debug, PartialEq)]
enum Op {
    Add,
    Sub,
    Mul,
    Div,
    Floor,
    Ceil,
    Min,
    Max,
    Clamp,
    Lt,
    Lte,
    Gt,
    Gte,
    Eq,
    And,
    Or,
    Not,
    Delta,
}

#[derive(Debug)]
enum Instr {
    Int(i64),
    Bool(bool),
    Read(Box<str>),
    Apply(Op, [Reg; 3]),
    BranchFalse(Reg, usize),
    Jump(usize),
    Select {
        test: Reg,
        yes: Reg,
        no: Reg,
        kind: Kind,
    },
}

/// Immutable and cheap to clone. No snapshot, authorization or frame is cached.
#[derive(Clone, Debug)]
pub struct Plan {
    code: Arc<[Instr]>,
}

/// Small, caller-owned v8 LRU. Scope each cache to one verified artifact.
#[derive(Default)]
pub struct PlanCache {
    entries: Vec<(Value, Plan)>,
}

impl PlanCache {
    pub fn compile(&mut self, expr: &Value) -> Result<Plan, String> {
        // Compare against bounded, validated trees. Never hash, serialize or
        // clone an unverified (potentially arbitrarily deep) JSON value.
        if let Some(i) = self.entries.iter().position(|(key, _)| key == expr) {
            self.entries[..=i].rotate_right(1);
            return Ok(self.entries[0].1.clone());
        }
        let plan = Plan::compile(expr)?;
        if self.entries.len() == 16 {
            self.entries.pop();
        }
        self.entries.insert(0, (expr.clone(), plan.clone()));
        Ok(plan)
    }
}

impl Plan {
    /// Compile lowered v8 IR, including eager `and` and `or`.
    pub fn compile(expr: &Value) -> Result<Self, String> {
        compile::build(expr, false)
    }

    /// Opt into lazy `and`, `or` and `choose` with the same exact numeric rules.
    pub fn compile_short_circuit(expr: &Value) -> Result<Self, String> {
        compile::build(expr, true)
    }

    /// Upper bound on instructions (and frame slots) per invocation.
    pub fn instruction_count(&self) -> usize {
        self.code.len()
    }

    pub fn run(&self, values: &Value) -> Result<Value, String> {
        self.run_with_budget(values, &mut self.instruction_count())
    }

    /// Charge the caller's remaining allowance, including on failed evaluations.
    pub fn run_with_budget(&self, values: &Value, remaining: &mut usize) -> Result<Value, String> {
        let locals = values
            .as_object()
            .ok_or_else(|| format!("{INVALID}: expected local value map"))?;
        let mut frame: Vec<Option<Scalar>> = vec![None; self.code.len()];
        let mut pc = 0;
        // Instruction offsets double as single-assignment destination registers.
        while pc < self.code.len() {
            *remaining = remaining
                .checked_sub(1)
                .ok_or_else(|| format!("{LIMIT}: instruction budget"))?;
            let get = |r: Reg| frame[r].as_ref().ok_or(BAD_CODE);
            let result = match &self.code[pc] {
                Instr::Bool(b) => Scalar::Bool(*b),
                Instr::Int(n) => Scalar::Int(*n),
                Instr::Read(key) => {
                    let value = locals.get(key.as_ref()).ok_or_else(|| {
                        format!("E_UNRESOLVED_SYMBOL: missing local value: {key}")
                    })?;
                    Scalar::read(value)?
                }
                Instr::Apply(op, args) => {
                    let [a, b, c] = *args;
                    Scalar::apply(*op, get(a)?, get(b)?, get(c)?)?
                }
                Instr::BranchFalse(test, target) => {
                    pc = if get(*test)?.boolean()? {
                        pc + 1
                    } else {
                        *target
                    };
                    continue;
                }
                Instr::Jump(target) => {
                    pc = *target;
                    continue;
                }
                Instr::Select {
                    test,
                    yes,
                    no,
                    kind,
                } => {
                    let chosen = if get(*test)?.boolean()? { *yes } else { *no };
                    let value = frame[chosen].take().ok_or(BAD_CODE)?;
                    match (kind, &value) {
                        (Kind::Dynamic, _)
                        | (Kind::Bool, Scalar::Bool(_))
                        | (Kind::Number, Scalar::Int(_) | Scalar::Ratio(_)) => value,
                        _ => return Err(format!("{TYPE}: incompatible operands")),
                    }
                }
            };
            frame[pc] = Some(result);
            pc += 1;
        }
        Ok(frame.pop().flatten().ok_or(BAD_CODE)?.into_json())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn cache_hits_refresh_but_failed_compilation_does_not_evict() {
        let mut cache = PlanCache::default();
        let first = cache.compile(&json!(0)).unwrap();
        let second = cache.compile(&json!(1)).unwrap();
        for n in 2..16 {
            cache.compile(&json!(n)).unwrap();
        }
        assert!(cache.compile(&Value::Null).is_err());
        let hit = cache.compile(&json!(0)).unwrap();
        assert!(Arc::ptr_eq(&first.code, &hit.code));
        cache.compile(&json!(16)).unwrap();
        let miss = cache.compile(&json!(1)).unwrap();
        assert!(!Arc::ptr_eq(&second.code, &miss.code));
        assert_eq!(cache.entries.len(), 16);
    }
}
