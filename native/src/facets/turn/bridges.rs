use super::{require, Obj, Turn, LIMIT};
use pyo3::{
    prelude::*,
    types::{IntoPyDict, PyDict, PyList},
};

const PAYLOAD: [&str; 5] = ["emit", "to", "message", "decision", "choices"];

impl<'py> Turn<'py> {
    fn clock_of(&self, who: &Obj<'py>) -> PyResult<Obj<'py>> {
        self.host.call_method1("_clock", (&self.rt, who))
    }

    pub(super) fn send(&self, who: &Obj<'py>, emit: &Obj<'py>, parent: &Obj<'py>) -> PyResult<()> {
        let bridges = self.rt.get_item("bridges")?;
        let queue = self.rt.get_item("queue")?;
        let mut keys: Vec<String> = bridges
            .call_method0("keys")?
            .try_iter()?
            .map(|key| key?.extract())
            .collect::<PyResult<_>>()?;
        keys.sort();
        for key in keys {
            let bridge = bridges.get_item(&key)?;
            if !bridge.get_item("from")?.eq(who)? || !bridge.get_item("on")?.eq(emit)? {
                continue;
            }
            self.domain.call_method1("signal", (&key, &bridge))?;
            let clock = self.clock_of(&bridge.get_item("to")?)?;
            let due = self
                .rt
                .get_item("times")?
                .get_item(&clock)?
                .add(bridge.get_item("delay")?)?;
            require(
                queue.len()? < 4096 && due.lt(LIMIT)?,
                "域任务队列或时间超限",
            )?;
            let task = PyDict::new(self.py);
            for field in PAYLOAD {
                task.set_item(field, bridge.get_item(field)?)?;
            }
            task.set_item("at", due)?;
            task.set_item("clock", clock)?;
            task.set_item("parent", parent)?;
            task.set_item("bridge", key)?;
            queue.call_method1("append", (task,))?;
        }
        Ok(())
    }

    pub(super) fn deliver(&self, task: &Obj<'py>) -> PyResult<()> {
        let who = task.get_item("to")?;
        require(
            task.get_item("clock")?.eq(self.clock_of(&who)?)?,
            "投递时钟不符",
        )?;
        let key = task.get_item("bridge")?;
        let parent = task.get_item("parent")?;
        if !key.is_none() {
            let bridge = self.rt.get_item("bridges")?.call_method1("get", (&key,))?;
            const INVALID: &str = "桥投递与通道不符";
            require(bridge.is_truthy()? && parent.is_truthy()?, INVALID)?;
            for field in PAYLOAD {
                require(task.get_item(field)?.eq(bridge.get_item(field)?)?, INVALID)?;
            }
            let kwargs = [("receiving", true)].into_py_dict(self.py)?;
            self.domain
                .call_method("signal", (&key, bridge), Some(&kwargs))?;
        }
        let message = task.get_item("message")?;
        let visible = [
            ("type", task.get_item("emit")?),
            ("message", message.clone()),
            ("at", task.get_item("at")?),
        ]
        .into_py_dict(self.py)?;
        let data = visible.copy()?;
        data.set_item("target", &who)?;
        data.set_item("parent", parent)?;
        data.set_item("bridge", key)?;
        self.event(&data)?;
        let inbox = self
            .rt
            .get_item("inbox")?
            .call_method1("setdefault", (&who, PyList::empty(self.py)))?;
        let inbox = inbox.cast::<PyList>()?;
        inbox.append(visible)?;
        if inbox.len() > 64 {
            inbox.del_slice(0, inbox.len() - 64)?;
        }
        if task.get_item("decision")?.is_truthy()? {
            self.pending(&who, message, task.get_item("choices")?)?;
        }
        Ok(())
    }
}
