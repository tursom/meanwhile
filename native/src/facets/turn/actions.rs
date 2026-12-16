use super::{get, require, waiting, Obj, Turn, ACK, ANSWER_FIRST};
use pyo3::{
    prelude::*,
    types::{IntoPyDict, PyDict, PyInt, PyList, PyString},
};
use std::collections::HashSet;

fn dump<'py>(model: &Obj<'py>) -> PyResult<Obj<'py>> {
    let kwargs = [("mode", "json")].into_py_dict(model.py())?;
    model.call_method("model_dump", (), Some(&kwargs))
}

fn authorized(action: &Obj<'_>, who: &Obj<'_>) -> PyResult<bool> {
    let roles = [("actor", format!("node:{who}"))].into_py_dict(action.py())?;
    Ok(action.getattr("roles")?.eq(roles)?
        && !action.getattr("expected_generations")?.is_truthy()?)
}

impl<'py> Turn<'py> {
    fn guard(&self, facet: &Obj<'py>, guard: &Obj<'py>) -> PyResult<()> {
        let kwargs = [("write", false)].into_py_dict(self.py)?;
        self.domain.call_method("check", (), Some(&kwargs))?;
        let kernel = self.host.getattr("kernel")?;
        let graph = self.rt.get_item("graph")?;
        // A layer is narrower than the set of all nodes on its clock.
        let owners = PyDict::new(self.py);
        for (key, node) in graph.get_item("nodes")?.cast::<PyDict>()?.iter() {
            owners.set_item(key, node.get_item("layer")?)?;
        }
        let selection =
            kernel.call_method1("selection", (graph, owners, facet.get_item("layer")?))?;
        let values = kernel.call_method1(
            "derive",
            (
                self.rt.get_item("programs")?,
                self.rt.get_item("bindings")?,
                selection,
            ),
        )?;
        let row = values.call_method1("get", (guard.get_item("node")?, PyDict::new(self.py)))?;
        let value = row.call_method1("get", (guard.get_item("field")?,))?;
        require(
            value.is_exact_instance_of::<PyInt>() && value.le(guard.get_item("maximum")?)?,
            "派生值不满足动作条件",
        )
    }

    fn move_to(&self, facet: &Obj<'py>, params: &Obj<'py>) -> PyResult<()> {
        let layer = self.host.call_method1("layer", (&self.rt,))?;
        require(
            layer.get_item("space")?.eq("graph")? && params.len()? == 1 && params.contains("to")?,
            "移动参数无效",
        )?;
        let location = self.py.import("domains.evolution_view")?.call_method1(
            "location",
            (
                self.rt.get_item("graph")?,
                layer,
                facet.get_item("position")?,
            ),
        )?;
        let dest = params.get_item("to")?;
        require(
            dest.is_instance_of::<PyString>() && location.get_item(1)?.contains(&dest)?,
            "没有可通行的路径",
        )?;
        facet.set_item("position", dest)
    }

    fn action(&mut self, action: &Obj<'py>, spec: &Obj<'py>) -> PyResult<()> {
        let who = self.rt.get_item("active")?;
        let facets = self.rt.get_item("facets")?;
        let facet = facets.get_item(&who)?;
        require(
            spec.is_truthy()? && spec.get_item("facet")?.eq(&who)? && authorized(action, &who)?,
            "动作未授权或身份不符",
        )?;
        let at = get(spec, "at")?;
        require(
            !at.is_truthy()? || at.eq(facet.get_item("position")?)?,
            "动作前置地点不符",
        )?;
        require(
            spec.get_item("duration")?.le(self.now - self.start)?,
            "动作耗时不足",
        )?;
        let guard = get(spec, "guard")?;
        if guard.is_truthy()? {
            self.guard(&facet, &guard)?;
        }
        let params = action.getattr("params")?;
        if spec.get_item("move")?.is_truthy()? {
            self.move_to(&facet, &params)?;
        } else {
            require(!params.is_truthy()?, "动作不接受参数")?;
        }
        let emit = get(spec, "emit")?;
        if emit.is_truthy()? {
            let data = PyDict::new(self.py);
            data.set_item("type", &emit)?;
            data.set_item("source", &who)?;
            data.set_item("at", self.now)?;
            data.set_item("action", action.getattr("id")?)?;
            let event = self.event(&data)?;
            let parent = event.get_item("id")?;
            self.react(&PyList::new(self.py, [event])?)?;
            self.send(&who, &emit, &parent)?;
        }
        let switch = get(spec, "switch")?;
        if switch.is_truthy()? {
            require(
                facets
                    .get_item(&switch)?
                    .get_item("actor")?
                    .eq(facet.get_item("actor")?)?,
                "切换不得改变身份",
            )?;
            self.rt.set_item("active", switch)?;
            self.switched = true;
        }
        Ok(())
    }

    fn dispatch(&mut self, actions: &[Obj<'py>], applied: &Bound<'py, PyList>) -> PyResult<()> {
        let jobs = get(&self.rt, "jobs")?;
        if jobs.is_truthy()? {
            let types = jobs.get_item("actions")?;
            let mut count = 0;
            for action in actions {
                if types.contains(action.getattr("type")?)? {
                    count += 1;
                }
            }
            if count > 0 {
                require(count == actions.len(), "并发意图不可混入串行动作")?;
                for action in actions {
                    applied.append(dump(action)?)?;
                }
                let events = self
                    .host
                    .getattr("jobs")?
                    .call_method1("act", (&self.rt, &self.clock, self.now, applied))?;
                for event in events.try_iter()? {
                    self.event(&event?)?;
                }
                return Ok(());
            }
        }
        let specs = self.rt.get_item("actions")?;
        let mut spent = 0_i128;
        for action in actions {
            let spec =
                specs.call_method1("get", (action.getattr("type")?, PyDict::new(self.py)))?;
            spent += i128::from(
                spec.call_method1("get", ("duration", 0))?
                    .extract::<i64>()?,
            );
            require(
                spent <= i128::from(self.target - self.start),
                "累计动作耗时不足",
            )?;
            self.action(action, &spec)?;
            applied.append(dump(action)?)?;
            if self.switched {
                require(
                    actions.len() == 1 && self.target == self.start,
                    "切换必须单独进行",
                )?;
            }
            if self.interrupt()? {
                break;
            }
        }
        Ok(())
    }

    pub(super) fn play(mut self, request: Obj<'py>) -> PyResult<Bound<'py, PyDict>> {
        let advance = request.getattr("advance")?;
        let ticks = if advance.hasattr("ticks")? {
            advance.getattr("ticks")?
        } else {
            0_i64.into_pyobject(self.py)?.into_any()
        };
        if ticks.is_truthy()? {
            let clock = advance.getattr("clock")?;
            require(
                clock.eq(&self.clock)? && !clock.eq(self.rt.get_item("native")?)?,
                "不能推进非活动钟或原生钟",
            )?;
        }
        let actions: Vec<Obj<'py>> = request.getattr("actions")?.extract()?;
        let mut ids = HashSet::new();
        for action in &actions {
            require(
                ids.insert(action.getattr("id")?.extract::<String>()?),
                "动作 ID 重复",
            )?;
        }
        let queue = waiting(&self.rt)?;
        let applied = PyList::empty(self.py);
        if queue.is_truthy()? {
            require(!ticks.is_truthy()? && actions.len() == 1, ANSWER_FIRST)?;
            let action = &actions[0];
            let kind = action.getattr("type")?;
            require(
                queue.get_item(0)?.get_item("choices")?.contains(&kind)?,
                ANSWER_FIRST,
            )?;
            queue.call_method1("pop", (0,))?;
            if kind.eq(ACK)? {
                require(
                    authorized(action, &self.rt.get_item("active")?)?
                        && !action.getattr("params")?.is_truthy()?,
                    "确认动作不合法",
                )?;
                applied.append(dump(action)?)?;
            }
        }
        self.run(&ticks)?;
        if self.reason.is_none() && applied.is_empty() && !actions.is_empty() {
            self.dispatch(&actions, &applied)?;
        }
        let py = self.py;
        let report = self.finish()?;
        let receipt = PyDict::new(py);
        receipt.set_item("input", request.getattr("input")?)?;
        receipt.set_item(
            "narration",
            report
                .get_item("reason")?
                .unwrap_or(dump(&request)?.get_item("narration")?),
        )?;
        receipt.set_item("minutes", 0)?;
        receipt.set_item("advance", dump(&advance)?)?;
        receipt.set_item("actions", applied)?;
        receipt.set_item("payments", PyList::empty(py))?;
        receipt.set_item("changes", PyDict::new(py))?;
        receipt.set_item("evolution_report", report)?;
        Ok(receipt)
    }
}
