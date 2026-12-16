use super::quantities::{adjust, field, integer, number};
use num_bigint::BigUint;
use num_traits::Zero;
use pyo3::{
    exceptions::PyValueError,
    prelude::*,
    types::{IntoPyDict, PyDict},
};

type Dict<'py> = Bound<'py, PyDict>;

fn check(ok: bool, reason: &'static str) -> PyResult<()> {
    if ok {
        Ok(())
    } else {
        Err(PyValueError::new_err(reason))
    }
}

fn lookup<'py>(
    components: &Dict<'py>,
    owner: &str,
    key: &str,
) -> PyResult<Option<Bound<'py, PyAny>>> {
    match components.get_item(owner)? {
        Some(attached) => attached.cast::<PyDict>()?.get_item(key),
        None => Ok(None),
    }
}

fn component<'py>(components: &Dict<'py>, owner: &str, key: &str) -> PyResult<Bound<'py, PyAny>> {
    lookup(components, owner, key)?
        .filter(|v| !v.is_none())
        .ok_or_else(|| PyValueError::new_err(format!("{owner} 未挂载 {key}")))
}

fn put<'py>(edits: &Dict<'py>, owner: &str, key: &str, patch: &Bound<'py, PyAny>) -> PyResult<()> {
    edits.set_item(owner, [(key, patch)].into_py_dict(edits.py())?)
}

fn transfer(
    edits: &Dict<'_>,
    components: &Dict<'_>,
    source: &str,
    target: &str,
    amount: BigUint,
    limit: u64,
) -> PyResult<()> {
    check(source != target, "转移双方不能相同")?;
    let py = edits.py();
    for key in ["fluids.FluidDeposit", "fluids.FluidBatch"] {
        let (Some(from), Some(to)) = (
            lookup(components, source, key)?,
            lookup(components, target, key)?,
        ) else {
            continue;
        };
        if !from.is_truthy()? || !to.is_truthy()? {
            continue;
        }
        check(
            from.get_item("substance")?.eq(to.get_item("substance")?)?,
            "只能转移同种物质",
        )?;
        let before = field(&from, "volume")?;
        check(before >= amount, "来源流体不足")?;
        let total = field(&to, "volume")? + &amount;
        check(total <= limit.into(), "转移后数量溢出")?;
        for (owner, volume) in [(source, before - amount), (target, total)] {
            let patch = [("volume", integer(py, &volume)?)].into_py_dict(py)?;
            put(edits, owner, key, &patch)?;
        }
        return Ok(());
    }
    Err(PyValueError::new_err("两端须挂载同一种流体批次组件"))
}

fn transition(op: &str, row: &Bound<'_, PyAny>, patch: &Dict<'_>) -> PyResult<()> {
    let (alias, allowed, next, error): (_, &[&str], _, _) = match op {
        "lock" => ("state", &["unlocked"], "locked", "贞操锁状态不匹配"),
        "unlock" => ("state", &["locked"], "unlocked", "贞操锁状态不匹配"),
        "apply_restraint" => (
            "state",
            &["stored", "removed"],
            "applied",
            "束缚具已经处于使用状态",
        ),
        "remove_restraint" => ("state", &["applied"], "removed", "束缚具未在使用中"),
        "apply_insertable" => (
            "status",
            &["stored", "removed"],
            "applied",
            "插入物已经处于使用状态",
        ),
        "remove_insertable" => (
            "status",
            &["applied", "active"],
            "removed",
            "插入物未在使用中",
        ),
        "attach_weight" => (
            "status",
            &["stored", "removed"],
            "applied",
            "坠重已经处于使用状态",
        ),
        "remove_weight" => ("status", &["applied"], "removed", "坠重未处于使用状态"),
        "displace" => ("state", &["worn"], "displaced", "只有穿着的覆盖物可以移开"),
        "restore" => (
            "state",
            &["displaced", "removed"],
            "worn",
            "覆盖物不在可恢复状态",
        ),
        "start_edge" => ("state", &["declared"], "active", "高风险协议须先声明再启动"),
        "end_edge" => (
            "state",
            &["active", "paused"],
            "ended",
            "高风险协议未在运行中",
        ),
        "climax" => (
            "phase",
            &["aroused", "edging"],
            "climax",
            "只有兴奋或临界状态可以结算高潮",
        ),
        _ => return Err(PyValueError::new_err("未知标准库动作")),
    };
    let current: String = row.get_item(alias)?.extract()?;
    check(allowed.contains(&current.as_str()), error)?;
    patch.set_item(alias, next)
}

// Python binds roles and checks argument shapes/types. Only read the attached
// components the operation needs, keeping unrelated snapshot data out of the ABI.
#[pyfunction]
#[pyo3(signature = (op, state, owner, key, params, limit, peer=""))]
pub fn standard_action<'py>(
    op: &str,
    state: &Bound<'py, PyAny>,
    owner: &str,
    key: &str,
    params: &Dict<'py>,
    limit: u64,
    peer: &str,
) -> PyResult<Dict<'py>> {
    let py = state.py();
    let components = state.get_item("components")?.cast_into::<PyDict>()?;
    let edits = PyDict::new(py);
    let patch = PyDict::new(py);
    match op {
        "set" => {
            put(&edits, owner, key, params.copy()?.as_any())?;
            return Ok(edits);
        }
        "transfer" => {
            transfer(
                &edits,
                &components,
                owner,
                peer,
                field(params, "amount")?,
                limit,
            )?;
            return Ok(edits);
        }
        "insert" => {
            let object = peer
                .strip_prefix("item:")
                .ok_or_else(|| PyValueError::new_err("插入物须为已存在物品"))?;
            check(
                state.get_item("items")?.contains(object)?,
                "插入物须为已存在物品",
            )?;
            check(
                lookup(&components, owner, key)?.is_none(),
                "已有插入状态，不能重复挂载",
            )?;
            if let Some(dilation) = lookup(&components, owner, "sexuality.Dilation")? {
                check(
                    field(params, "girth")? <= field(&dilation, "trained")?,
                    "插入围度超过已训练上限",
                )?;
            }
            patch.set_item("object", object)?;
            patch.set_item("depth", params.as_any().get_item("depth")?)?;
            patch.set_item("girth", params.as_any().get_item("girth")?)?;
            patch.set_item("state", "inserted")?;
            put(&edits, owner, key, &patch)?;
            return Ok(edits);
        }
        "stimulate" => {
            for (alias, amount) in params {
                if !number(&amount)?.is_zero() {
                    patch.set_item(alias, [("increase", amount)].into_py_dict(py)?)?;
                }
            }
            check(!patch.is_empty(), "刺激至少需要一项正增量")?;
        }
        _ => {}
    }
    let row = component(&components, owner, key)?;
    match op {
        "stimulate" => {}
        "withdraw" => {
            put(&edits, owner, key, py.None().bind(py))?;
            return Ok(edits);
        }
        "climax" => {
            transition(op, &row, &patch)?;
            patch.set_item("orgasms", [("increase", 1)].into_py_dict(py)?)?;
        }
        "recover" => {
            let minutes = field(params, "minutes")?;
            let cooldown = field(&row, "cooldown")?;
            if !cooldown.is_zero() {
                patch.set_item(
                    "cooldown",
                    integer(py, &(&cooldown - (&cooldown).min(&minutes)))?,
                )?;
            }
            for alias in ["fatigue", "soreness"] {
                let amount = field(&row, alias)?.min(minutes.clone());
                if !amount.is_zero() {
                    patch.set_item(
                        alias,
                        [("decrease", integer(py, &amount)?)].into_py_dict(py)?,
                    )?;
                }
            }
            check(!patch.is_empty(), "当前没有需要恢复的疲劳或冷却")?;
        }
        "stretch" => {
            let diameter = field(params, "diameter")?;
            check(
                diameter <= field(&row, "trained")?,
                "当前口径不能超过已训练上限",
            )?;
            check(diameter != field(&row, "current")?, "口径没有变化")?;
            patch.set_item("current", integer(py, &diameter)?)?;
        }
        "lock" | "unlock" => {
            let actor = peer
                .split_once(':')
                .map(|(_, id)| id)
                .filter(|id| !id.is_empty())
                .unwrap_or(peer);
            check(
                row.get_item("keyholder")?.eq(actor)?,
                "只有钥匙持有人可以锁定或解锁",
            )?;
            transition(op, &row, &patch)?;
        }
        "intensity" => {
            let value = field(params, "intensity")?;
            check(
                value <= field(&row, "max_intensity")?,
                "强度超过设备安全上限",
            )?;
            check(value != field(&row, "intensity")?, "强度没有变化")?;
            patch.set_item("intensity", integer(py, &value)?)?;
        }
        "clean_device" => {
            check(
                !row.get_item("state")?.eq("clean")? || !row.get_item("uses_since_clean")?.eq(0)?,
                "设备已经是清洁状态",
            )?;
            patch.set_item("state", "clean")?;
            patch.set_item("uses_since_clean", 0)?;
        }
        "attach_weight" | "remove_weight" => {
            let target = component(&components, peer, "sexuality.Scrotum")?;
            transition(op, &row, &patch)?;
            let load = field(&target, "load")?;
            let mass = field(&row, "mass")?;
            let load = if op == "remove_weight" {
                check(load >= mass, "目标当前负重不足，不能移除该重量")?;
                load - mass
            } else {
                load + mass
            };
            check(load <= limit.into(), "负重溢出")?;
            put(&edits, owner, key, &patch)?;
            put(
                &edits,
                peer,
                "sexuality.Scrotum",
                [("load", integer(py, &load)?)].into_py_dict(py)?.as_any(),
            )?;
            return Ok(edits);
        }
        "consume" => {
            let volume = field(&row, "volume")?;
            let amount = field(params, "amount")?;
            check(volume >= amount, "流体残留不足")?;
            let left = volume - amount;
            patch.set_item("volume", integer(py, &left)?)?;
            if left.is_zero() {
                patch.set_item("condition", "absorbed")?;
            }
        }
        "clean_deposit" => {
            check(
                !row.get_item("condition")?.eq("cleaned")? || !row.get_item("volume")?.eq(0)?,
                "残留已经清理",
            )?;
            patch.set_item("condition", "cleaned")?;
            patch.set_item("volume", 0)?;
        }
        "wet" => {
            let wetness = field(&row, "wetness")? + field(params, "increase")?;
            check(wetness <= 100u32.into(), "潮湿程度不能超过 100")?;
            patch.set_item("wetness", integer(py, &wetness)?)?;
            if wetness == 100u32.into() {
                patch.set_item("state", "soaked")?;
            }
        }
        "tension" => {
            let status: String = row.get_item("state")?.extract()?;
            check(
                matches!(status.as_str(), "active" | "emergency"),
                "悬吊未处于可调整张力的状态",
            )?;
            let value = field(params, "tension")?;
            check(value != field(&row, "tension")?, "张力没有变化")?;
            patch.set_item("tension", integer(py, &value)?)?;
        }
        "fill" | "drain" => {
            put(
                &edits,
                owner,
                key,
                adjust(&row, key, op == "fill", params)?.as_any(),
            )?;
            return Ok(edits);
        }
        _ => transition(op, &row, &patch)?,
    }
    put(&edits, owner, key, &patch)?;
    Ok(edits)
}
