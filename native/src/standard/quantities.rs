use num_bigint::BigUint;
use num_traits::{ToPrimitive, Zero};
use pyo3::{
    exceptions::{PyValueError, PyZeroDivisionError},
    prelude::*,
    types::{IntoPyDict, PyBytes, PyDict, PyInt},
};

pub const RESERVOIR: &str = "physiology.Reservoir";
pub const BLADDER: &str = "physiology.Bladder";

// Component quantities and elapsed minutes (unlike action arguments) have no
// fixed width. Avoid decimal strings and Python's decimal digit limit.
pub fn number(value: &Bound<'_, PyAny>) -> PyResult<BigUint> {
    if let Ok(n) = value.extract::<u64>() {
        return Ok(n.into());
    }
    let bits: usize = value.call_method0("bit_length")?.extract()?;
    let data = value.call_method1("to_bytes", (bits.div_ceil(8), "little"))?;
    Ok(BigUint::from_bytes_le(data.cast::<PyBytes>()?.as_bytes()))
}

pub fn integer<'py>(py: Python<'py>, n: &BigUint) -> PyResult<Bound<'py, PyAny>> {
    if let Some(n) = n.to_u64() {
        return Ok(n.into_pyobject(py)?.into_any());
    }
    let data = PyBytes::new(py, &n.to_bytes_le());
    py.get_type::<PyInt>()
        .call_method1("from_bytes", (data, "little"))
}

pub fn field(row: &Bound<'_, PyAny>, name: &str) -> PyResult<BigUint> {
    number(&row.get_item(name)?)
}

struct Volume {
    current: BigUint,
    capacity: BigUint,
}

impl Volume {
    fn read(row: &Bound<'_, PyAny>) -> PyResult<Self> {
        let volume = row.get_item("volume")?;
        Ok(Self {
            current: field(&volume, "current")?,
            capacity: field(&volume, "capacity")?,
        })
    }

    fn write(&self, patch: &Bound<'_, PyDict>, current: &BigUint) -> PyResult<()> {
        let py = patch.py();
        let volume = [
            ("current", integer(py, current)?),
            ("capacity", integer(py, &self.capacity)?),
        ];
        patch.set_item("volume", volume.into_py_dict(py)?)
    }
}

pub fn advance<'py>(
    row: &Bound<'py, PyAny>,
    key: &str,
    minutes: &BigUint,
) -> PyResult<Bound<'py, PyDict>> {
    let py = row.py();
    let patch = PyDict::new(py);
    let v = Volume::read(row)?;
    let (amount, cycle) = if key == BLADDER {
        ("urine_amount", "cycle_minutes")
    } else {
        ("fill_amount", "fill_minutes")
    };
    let amount = field(row, amount)?;
    let mut current = v.current.clone();
    if !amount.is_zero() {
        let cycle = field(row, cycle)?;
        if cycle.is_zero() {
            return Err(PyZeroDivisionError::new_err(
                "integer division or modulo by zero",
            ));
        }
        let progress = field(row, "progress_minutes")?;
        let elapsed = minutes + &progress;
        let remainder = &elapsed % &cycle;
        if remainder != progress {
            patch.set_item("progress_minutes", integer(py, &remainder)?)?;
        }
        current = (current + (elapsed / cycle) * amount).min(v.capacity.clone());
        if current != v.current {
            v.write(&patch, &current)?;
        }
    }
    if key == BLADDER && field(row, "other_volume")? > current {
        patch.set_item("other_volume", integer(py, &current)?)?;
    }
    let full = current >= v.capacity;
    if !row.get_item("overflowing")?.eq(full)? {
        patch.set_item("overflowing", full)?;
    }
    Ok(patch)
}

pub fn adjust<'py>(
    row: &Bound<'py, PyAny>,
    key: &str,
    fill: bool,
    params: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyDict>> {
    let py = row.py();
    let amount = field(params, "amount")?;
    let v = Volume::read(row)?;
    let bladder = key == BLADDER;
    let current = if fill {
        (&v.current + &amount).min(v.capacity.clone())
    } else if v.current.is_zero() {
        return Err(PyValueError::new_err(if bladder {
            "膀胱已经排空"
        } else {
            "储备已经为空"
        }));
    } else {
        &v.current - (&amount).min(&v.current)
    };
    let full = current >= v.capacity;
    let patch = PyDict::new(py);
    v.write(&patch, &current)?;
    let mut unchanged = fill && current == v.current && row.get_item("overflowing")?.eq(full)?;
    if bladder {
        let before = field(row, "other_volume")?;
        let other = if fill {
            &before + amount
        } else {
            before.clone()
        }
        .min(current);
        let content = if fill {
            params.get_item("content")?
        } else if other.is_zero() {
            "无".into_pyobject(py)?.into_any()
        } else {
            row.get_item("other_content")?
        };
        unchanged = unchanged && other == before && row.get_item("other_content")?.eq(&content)?;
        patch.set_item("other_volume", integer(py, &other)?)?;
        patch.set_item("other_content", content)?;
    }
    if unchanged {
        return Err(PyValueError::new_err(if bladder {
            "膀胱已满溢，没有可灌入容量"
        } else {
            "储备已满溢，没有可填入容量"
        }));
    }
    patch.set_item("overflowing", full)?;
    Ok(patch)
}
