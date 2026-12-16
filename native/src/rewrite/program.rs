//! The rulebook has already type-checked these local SSA blocks. A boolean
//! occupies one integer slot (0 or 1); None propagates even through and/or.
use pyo3::{exceptions::PyValueError, prelude::*, types::PyDict};
use std::collections::BTreeMap;

type Scalar = Option<i64>;
// A value outside the machine range must fail only if the block reads it.
type Input = Result<Scalar, &'static str>;
type Deltas = BTreeMap<String, i64>;

#[derive(Clone, Copy)]
enum Arg {
    Literal(i64),
    Input(usize),
    Temp(usize),
}

impl Arg {
    fn load(
        node: &Bound<'_, PyAny>,
        slots: &BTreeMap<String, usize>,
        depth: usize,
    ) -> PyResult<Self> {
        if !node.is_instance_of::<PyDict>() {
            return Ok(Self::Literal(node.extract()?));
        }
        let field: String = node.get_item("field")?.extract()?;
        if let Some(&i) = slots.get(&field) {
            return Ok(Self::Input(i));
        }
        field
            .strip_prefix('t')
            .and_then(|s| s.parse().ok())
            .filter(|&i| i < depth)
            .map(Self::Temp)
            .ok_or_else(|| PyValueError::new_err("无效的规则局部引用"))
    }

    fn get(self, inputs: &[Input], temps: &[Scalar], limit: i64) -> PyResult<Scalar> {
        let v = match self {
            Self::Literal(n) => Some(n),
            Self::Input(i) => inputs[i].map_err(PyValueError::new_err)?,
            Self::Temp(i) => temps[i],
        };
        v.map(|n| checked(n.into(), limit)).transpose()
    }
}

pub(super) fn checked(n: i128, limit: i64) -> PyResult<i64> {
    if n.unsigned_abs() > limit as u128 {
        return Err(PyValueError::new_err("规则整数溢出"));
    }
    Ok(n as i64)
}

type Op = fn(i128, i128) -> i128;

fn operation(name: &str) -> PyResult<Op> {
    Ok(match name {
        "add" => |a, b| a + b,
        "sub" => |a, b| a - b,
        "mul" => |a, b| a * b,
        "min" => i128::min,
        "max" => i128::max,
        "lt" => |a, b| (a < b).into(),
        "lte" => |a, b| (a <= b).into(),
        "gt" => |a, b| (a > b).into(),
        "gte" => |a, b| (a >= b).into(),
        "eq" => |a, b| (a == b).into(),
        "and" => |a, b| a & b,
        "or" => |a, b| a | b,
        "not" => |a, _| 1 - a,
        _ => return Err(PyValueError::new_err("未知规则运算符")),
    })
}

struct Block {
    steps: Vec<(Op, Arg, Arg)>,
    result: Arg,
}

impl Block {
    fn load(block: &Bound<'_, PyAny>, slots: &BTreeMap<String, usize>) -> PyResult<Self> {
        let mut steps = Vec::new();
        for step in block.getattr("steps")?.try_iter()? {
            let step = step?;
            let name: String = step.get_item("op")?.extract()?;
            let args = step.get_item("args")?;
            let arg = |i: usize| Arg::load(&args.get_item(i)?, slots, steps.len());
            steps.push((
                operation(&name)?,
                arg(0)?,
                if name == "not" {
                    Arg::Literal(0)
                } else {
                    arg(1)?
                },
            ));
        }
        let result = Arg::load(&block.getattr("result")?, slots, steps.len())?;
        Ok(Self { steps, result })
    }

    fn run(&self, inputs: &[Input], temps: &mut Vec<Scalar>, limit: i64) -> PyResult<Scalar> {
        temps.clear();
        for &(op, left, right) in &self.steps {
            let pair = (
                left.get(inputs, temps, limit)?,
                right.get(inputs, temps, limit)?,
            );
            temps.push(match pair {
                (Some(a), Some(b)) => Some(checked(op(a.into(), b.into()), limit)?),
                _ => None,
            });
        }
        self.result.get(inputs, temps, limit)
    }
}

pub(super) struct Program {
    slots: Vec<String>,
    effects: Vec<(usize, Block, Block)>,
}

impl Program {
    pub fn load(bound: &Bound<'_, PyAny>) -> PyResult<Self> {
        let selection = bound.getattr("selection")?;
        let mut slots = Vec::new();
        for name in ["properties", "inputs"] {
            for (_, slot) in selection.getattr(name)?.cast::<PyDict>()?.iter() {
                slots.push(slot.extract::<String>()?);
            }
        }
        let indices: BTreeMap<_, _> = slots
            .iter()
            .cloned()
            .enumerate()
            .map(|(i, s)| (s, i))
            .collect();
        let mut effects = Vec::new();
        for effect in bound.getattr("program")?.try_iter()? {
            let effect = effect?;
            let target: String = effect.getattr("target")?.extract()?;
            let index = indices
                .get(&target)
                .ok_or_else(|| PyValueError::new_err("无效的规则目标"))?;
            effects.push((
                *index,
                Block::load(&effect.getattr("guard")?, &indices)?,
                Block::load(&effect.getattr("delta")?, &indices)?,
            ));
        }
        Ok(Self { slots, effects })
    }

    pub fn reduce(&self, frame: &Bound<'_, PyAny>, limit: i64) -> PyResult<Deltas> {
        // Room/time values are checked only when read, after target/guard gating.
        let inputs = self
            .slots
            .iter()
            .map(|slot| {
                let value = frame.get_item(slot)?;
                Ok(value.extract::<Scalar>().map_err(|_| "规则整数溢出"))
            })
            .collect::<PyResult<Vec<_>>>()?;
        let mut sums = vec![0_i128; inputs.len()];
        let mut seen = vec![false; inputs.len()];
        let mut order = Vec::new();
        let mut temps = Vec::new();
        for (target, guard, delta) in &self.effects {
            if inputs[*target].map_err(PyValueError::new_err)?.is_none()
                || guard.run(&inputs, &mut temps, limit)? != Some(1)
            {
                continue;
            }
            if let Some(n) = delta.run(&inputs, &mut temps, limit)? {
                if !seen[*target] {
                    seen[*target] = true;
                    order.push(*target);
                }
                sums[*target] += i128::from(n);
            }
        }
        let mut result = Deltas::new();
        // Check complete sums in first-contribution order, not declaration order.
        for index in order {
            let sum = sums[index];
            i64::try_from(sum).map_err(|_| PyValueError::new_err("integer outside range"))?;
            result.insert(self.slots[index].clone(), checked(sum, limit)?);
        }
        Ok(result)
    }
}
