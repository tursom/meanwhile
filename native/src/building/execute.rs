//! PyO3 adapter for an already bound action. Update just the participating
//! records in place. The queue freezes each effect before the next action.
use super::Stock;
use pyo3::{
    exceptions::PyValueError,
    prelude::*,
    types::{PyDict, PyList, PySet, PyString},
};

type Obj<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

const DEVICE: &str = "reality.Device";
const RESERVOIR: &str = "reality.Reservoir";
const MATERIAL: &str = "reality.Material";

struct Execution<'py> {
    state: Obj<'py>,
    config: Obj<'py>,
    scene: String,
    roles: Obj<'py>,
    params: Obj<'py>,
    result: Dict<'py>,
    captured: Dict<'py>,
    reads: Bound<'py, PySet>,
    effects: Bound<'py, PyList>,
}

#[pyfunction]
pub(super) fn building_execute<'py>(
    state: Obj<'py>,
    action: &Obj<'py>,
    scene: String,
    spec: &Obj<'py>,
    life: &Obj<'py>,
    group: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let py = state.py();
    let run = Execution {
        config: state.get_item("resources")?.get_item("building")?,
        state,
        scene,
        roles: action.get_item("roles")?,
        params: action.get_item("params")?,
        result: PyDict::new(py),
        captured: PyDict::new(py),
        reads: PySet::empty(py)?,
        effects: PyList::empty(py),
    };
    run.result.set_item("effects", &run.effects)?;
    run.result.set_item("reads", &run.reads)?;
    run.result.set_item("captured", &run.captured)?;
    run.reads.add((run.roles.get_item("actor")?, "spatial"))?;
    run.captured.set_item("status", "success")?;
    run.captured.set_item("scene", &run.scene)?;
    match action.get_item("type")?.extract::<String>()?.as_str() {
        "building.Materialize" => run.materialize(spec, life, group)?,
        "building.Process" => run.operate(Some(spec))?,
        "building.Drain" => run.operate(None)?,
        _ => return Err(PyValueError::new_err("构建动作角色不匹配")),
    }
    Ok(run.result)
}

impl<'py> Execution<'py> {
    fn materialize(&self, spec: &Obj<'py>, life: &Obj<'py>, group: &Obj<'py>) -> PyResult<()> {
        let py = self.state.py();
        let (template, name, tank) = if self.params.contains("detail")? {
            self.promote(group)?
        } else {
            let (template, name) = self.complete(spec)?;
            (template, name, None)
        };
        self.captured.set_item("template", &template)?;
        let parts = PyDict::new(py);
        if !spec.is_none() && spec.get_item("kind")?.eq("device")? {
            let device = PyDict::new(py);
            device.set_item("kind", template)?;
            parts.set_item(DEVICE, device)?;
        }
        if let Some(tank) = tank {
            parts.set_item(RESERVOIR, tank)?;
        }
        let record = self.create("item", name, &parts)?;
        if !life.is_none() {
            if !parts.is_empty() {
                return Err(PyValueError::new_err("受管库存和设备须持久保留"));
            }
            let detail = life.get_item("detail")?;
            if !detail.is_none() && !detail.get_item("scene")?.eq(&self.scene)? {
                return Err(PyValueError::new_err("降级目标不在当前场景"));
            }
            record.set_item("lifecycle", life)?;
        }
        Ok(())
    }

    fn complete(&self, spec: &Obj<'py>) -> PyResult<(Obj<'py>, Obj<'py>)> {
        let template = self.params.get_item("template")?;
        let policy = self
            .config
            .get_item("policies")?
            .call_method1("get", (&self.scene, "forbidden"))?;
        if policy.eq("listed")? {
            let slot = format!("{}.{template}", self.scene);
            let catalog = self
                .config
                .get_item("catalog")?
                .call_method1("get", (&self.scene,))?;
            let used = self.config.get_item("used")?;
            if catalog.is_none() || !catalog.contains(&template)? || used.contains(&slot)? {
                return Err(PyValueError::new_err("清单无可用条目"));
            }
            used.cast::<PyList>()?.append(slot)?;
        } else if !policy.eq("commonsense")? || !spec.get_item("kind")?.eq("ordinary")? {
            return Err(PyValueError::new_err("场景禁止补全此物品"));
        }
        self.captured.set_item("decision", "complete")?;
        self.captured.set_item("policy", policy)?;
        let name = self
            .params
            .call_method1("get", ("name", spec.get_item("name")?))?;
        Ok((template, name))
    }

    fn promote(&self, group: &Obj<'py>) -> PyResult<(Obj<'py>, Obj<'py>, Option<Dict<'py>>)> {
        let py = self.state.py();
        let key: String = self.params.get_item("detail")?.extract()?;
        let slot = format!("{}.{key}", self.scene);
        let room = self.state.get_item("scenes")?.get_item(&self.scene)?;
        let details = room.get_item("details")?;
        let before = details.get_item(&key)?;
        let sources = self.config.get_item("sources")?;
        let entry = sources.call_method1("get", (&slot, PyDict::new(py)))?;
        let source = PyDict::new(py);
        source.set_item("scene", &self.scene)?;
        source.set_item("key", &key)?;
        self.captured.set_item("decision", "promote_detail")?;
        self.captured.set_item("source", source)?;
        self.captured.set_item(
            "ambiguous",
            entry.call_method1("get", ("ambiguous", !entry.is_truthy()?))?,
        )?;
        self.captured
            .set_item("water_ml", entry.call_method1("get", ("water_ml", 0))?)?;
        let tank = if entry.contains("water_ml")? {
            let tank = PyDict::new(py);
            for field in ["water_ml", "capacity_ml"] {
                tank.set_item(field, entry.get_item(field)?)?;
            }
            Some(tank)
        } else {
            None
        };
        if group.is_none() {
            if self.params.contains("revision")? {
                return Err(PyValueError::new_err("没有可核销的集合清单"));
            }
            details.del_item(&key)?;
        } else {
            self.take_group(group, &slot, &details, &key, &before)?;
        }
        room.set_item(
            "last_updated",
            self.state.get_item("world")?.get_item("elapsed_minutes")?,
        )?;
        // Resolve the promoted name only after checking the public revision.
        let name = if entry.is_truthy()? {
            entry.get_item("name")?
        } else if !group.is_none() {
            group.get_item("name")?
        } else {
            before.clone()
        };
        if !name.is_instance_of::<PyString>() || !name.call_method0("strip")?.is_truthy()? {
            return Err(PyValueError::new_err("构建名称或类别不能为空"));
        }
        sources.call_method1("pop", (slot, py.None()))?;
        let effect = PyDict::new(py);
        effect.set_item("owner", format!("scene:{}", self.scene))?;
        effect.set_item("field", format!("details.{key}"))?;
        effect.set_item("before", before)?;
        effect.set_item("after", details.call_method1("get", (key,))?)?;
        self.effects.append(effect)?;
        Ok((entry.call_method1("get", ("template",))?, name, tank))
    }

    fn take_group(
        &self,
        group: &Obj<'py>,
        slot: &str,
        details: &Obj<'py>,
        key: &str,
        before: &Obj<'py>,
    ) -> PyResult<()> {
        let revision = group.get_item("revision")?;
        if !revision.eq(self.params.call_method1("get", ("revision",))?)? {
            return Err(PyValueError::new_err("集合修订号缺失或过期"));
        }
        let count = group.get_item("count")?;
        let text = group.get_item("text")?;
        if !before.eq(format!("{text}（剩余{count}件）"))? {
            return Err(PyValueError::new_err("集合背景与清单不一致"));
        }
        // Counts and high-water marks are unbounded model integers, unlike stock.
        // Keep the mark even when the last member removes the group.
        let high = self.config.call_method1("get", ("group_revision", 0))?;
        let next = if high.gt(&revision)? { high } else { revision }.add(1)?;
        self.config.set_item("group_revision", &next)?;
        let groups = self.config.get_item("groups")?;
        let left = count.sub(1)?;
        if left.is_truthy()? {
            group.set_item("count", &left)?;
            group.set_item("revision", next)?;
            groups.set_item(slot, group)?;
            details.set_item(key, format!("{text}（剩余{left}件）"))
        } else {
            groups.del_item(slot)?;
            details.del_item(key)
        }
    }

    fn create(&self, role: &str, name: Obj<'py>, parts: &Dict<'py>) -> PyResult<Dict<'py>> {
        let py = self.state.py();
        let key = self.params.get_item(role)?;
        let owner = format!("item:{key}");
        let location = PyDict::new(py);
        location.set_item("scene", &self.scene)?;
        location.set_item("relation", "at")?;
        location.set_item("target", py.None())?;
        location.set_item("anchor", py.None())?;
        let record = PyDict::new(py);
        record.set_item("name", name)?;
        record.set_item("extensions", PyDict::new(py))?;
        record.set_item("lifecycle", py.None())?;
        record.set_item("temperature", py.None())?;
        record.set_item("location", location)?;
        self.state.get_item("items")?.set_item(key, &record)?;
        if !parts.is_empty() {
            self.state.get_item("components")?.set_item(&owner, parts)?;
        }
        self.result.set_item("created", (role, &owner))?;
        let effect = PyDict::new(py);
        effect.set_item("owner", owner)?;
        effect.set_item("field", "*")?;
        effect.set_item("before", py.None())?;
        effect.set_item("after", &record)?;
        effect.set_item("components", parts)?;
        self.effects.append(effect)?;
        Ok(record)
    }

    fn write(
        &self,
        owner: &str,
        component: &str,
        field: &str,
        values: &Obj<'py>,
        after: u64,
    ) -> PyResult<()> {
        let effect = PyDict::new(self.state.py());
        effect.set_item("owner", owner)?;
        effect.set_item("field", format!("{component}.{field}"))?;
        effect.set_item("before", values.get_item(field)?)?;
        effect.set_item("after", after)?;
        values.set_item(field, after)?;
        self.effects.append(effect)
    }

    fn operate(&self, recipe: Option<&Obj<'py>>) -> PyResult<()> {
        let components = self.state.get_item("components")?;
        let device: String = self.roles.get_item("device")?.extract()?;
        let tank = components.get_item(&device)?.get_item(RESERVOIR)?;
        let water_ml = tank.get_item("water_ml")?.extract()?;
        for field in ["location", DEVICE, RESERVOIR] {
            self.reads.add((&device, field))?;
        }
        let Some(recipe) = recipe else {
            self.captured.set_item("discarded_ml", water_ml)?;
            return self.write(&device, RESERVOIR, "water_ml", &tank, 0);
        };
        let ingredient: String = self.roles.get_item("ingredient")?.extract()?;
        self.reads.add((&ingredient, "location"))?;
        self.reads.add((&ingredient, MATERIAL))?;
        let material = components.get_item(&ingredient)?.get_item(MATERIAL)?;
        let available = Stock {
            water_ml,
            portions: material.get_item("portions")?.extract()?,
        };
        let cost = Stock {
            water_ml: recipe.get_item("water_ml")?.extract()?,
            portions: recipe.get_item("portions")?.extract()?,
        };
        let remaining = match available.spend(&cost) {
            Ok(rest) => rest,
            Err(reason) => {
                self.captured.set_item("status", "blocked")?;
                self.captured.set_item("reason", reason)?;
                self.captured.set_item("water_ml", 0)?;
                return self.captured.set_item("portions", 0);
            }
        };
        self.write(&device, RESERVOIR, "water_ml", &tank, remaining.water_ml)?;
        self.write(
            &ingredient,
            MATERIAL,
            "portions",
            &material,
            remaining.portions,
        )?;
        self.captured.set_item("water_ml", cost.water_ml)?;
        self.captured.set_item("portions", cost.portions)?;
        let name = recipe.get_item("product")?;
        let product = PyDict::new(self.state.py());
        product.set_item("kind", &name)?;
        product.set_item("portions", 1)?;
        let parts = PyDict::new(self.state.py());
        parts.set_item(MATERIAL, product)?;
        self.create("product", name, &parts)?;
        Ok(())
    }
}
