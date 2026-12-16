//! Double-entry account edits, computed on private input copies.
use pyo3::{exceptions::PyValueError, prelude::*};
use std::collections::BTreeMap;

type Row = BTreeMap<String, u64>;
const LIMIT: u64 = (1 << 53) - 1;
const FIELDS: [&str; 8] = [
    "current",
    "capacity",
    "produced",
    "received",
    "emitted",
    "leaked",
    "transferred_out",
    "removed",
];

fn read(old: &Option<Row>) -> PyResult<Row> {
    match old {
        None => Ok(FIELDS.map(|k| (k.to_string(), 0)).into()),
        Some(row)
            if FIELDS
                .iter()
                .all(|k| row.get(*k).is_some_and(|n| *n <= LIMIT)) =>
        {
            Ok(row.clone())
        }
        _ => Err(PyValueError::new_err("账户数值超出安全范围")),
    }
}

fn add(row: &mut Row, field: &str, n: u64) -> PyResult<()> {
    let value = row.entry(field.to_string()).or_default();
    *value = value
        .checked_add(n)
        .filter(|n| *n <= LIMIT)
        .ok_or_else(|| PyValueError::new_err("账户数值超出安全范围"))?;
    Ok(())
}

fn diff(old: Option<Row>, mut row: Row) -> Row {
    if let Some(old) = old {
        row.retain(|k, v| old.get(k) != Some(v));
    }
    row
}

#[pyfunction]
#[pyo3(signature=(op, amount, source, target=None))]
pub fn standard_account(
    op: &str,
    amount: u64,
    source: Option<Row>,
    target: Option<Row>,
) -> PyResult<(Row, Row)> {
    if amount > LIMIT || (op != "capacity" && amount == 0) {
        return Err(PyValueError::new_err("账户数值超出安全范围"));
    }
    if op == "use" {
        let mut row = source.unwrap_or_default();
        add(&mut row, "uses", amount)?;
        return Ok((Row::from([("uses".into(), row["uses"])]), Row::new()));
    }
    let mut row = read(&source)?;
    let mut peer = Row::new();
    match op {
        "capacity" => {
            if source.is_some() && row["capacity"] == amount {
                return Err(PyValueError::new_err("账户容量没有变化"));
            }
            row.insert("capacity".into(), amount);
        }
        "transfer" => {
            let mut to = read(&target)?;
            if row["current"] < amount {
                return Err(PyValueError::new_err("来源当前存量不足"));
            }
            if to["capacity"] != 0 && to["current"] + amount > to["capacity"] {
                return Err(PyValueError::new_err("目标账户容量不足"));
            }
            row.insert("current".into(), row["current"] - amount);
            add(&mut row, "transferred_out", amount)?;
            add(&mut to, "current", amount)?;
            add(&mut to, "received", amount)?;
            peer = diff(target, to);
        }
        "flow:produce" | "flow:receive" => {
            let stored = if row["capacity"] == 0 {
                amount
            } else {
                amount.min(row["capacity"].saturating_sub(row["current"]))
            };
            add(
                &mut row,
                if op == "flow:produce" {
                    "produced"
                } else {
                    "received"
                },
                amount,
            )?;
            add(&mut row, "current", stored)?;
            add(&mut row, "leaked", amount - stored)?;
        }
        _ => {
            let field = match op {
                "flow:emit" => "emitted",
                "flow:leak" => "leaked",
                "flow:transfer_out" => "transferred_out",
                "flow:remove" => "removed",
                _ => return Err(PyValueError::new_err("未知账户流类")),
            };
            if row["current"] < amount {
                return Err(PyValueError::new_err("当前存量不足"));
            }
            row.insert("current".into(), row["current"] - amount);
            add(&mut row, field, amount)?;
        }
    }
    Ok((diff(source, row), peer))
}
