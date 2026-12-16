use std::collections::BTreeSet;

use pyo3::{
    exceptions::PyValueError,
    prelude::*,
    types::{IntoPyDict, PyDict, PyList},
};

mod actions;
mod bridges;

type Obj<'py> = Bound<'py, PyAny>;
const LIMIT: i64 = 1_000_000_000_000_000_000;
const ACK: &str = "core.Acknowledge";
const ANSWER_FIRST: &str = "请先回应待答项";

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(facets_native, m)?)?;
    m.add_function(wrap_pyfunction!(facets_play, m)?)
}

fn require(ok: bool, message: &'static str) -> PyResult<()> {
    if ok {
        Ok(())
    } else {
        Err(PyValueError::new_err(message))
    }
}

fn get<'py>(obj: &Obj<'py>, key: &str) -> PyResult<Obj<'py>> {
    obj.call_method1("get", (key,))
}

fn waiting<'py>(rt: &Obj<'py>) -> PyResult<Obj<'py>> {
    rt.get_item("pending")?
        .call_method1("get", (rt.get_item("active")?,))
}

#[pyfunction]
fn facets_native<'py>(rt: Obj<'py>, minutes: Obj<'py>) -> PyResult<Bound<'py, PyDict>> {
    let host = rt.py().import("domains.evolution")?;
    let layer = host.call_method1("layer", (&rt,))?;
    require(
        layer.get_item("space")?.eq("native")?,
        "请使用当前形态的 advance 接口",
    )?;
    require(!waiting(&rt)?.is_truthy()?, ANSWER_FIRST)?;
    let mut turn = Turn::bind(host, rt)?;
    turn.run(&minutes)?;
    turn.finish()
}

#[pyfunction]
fn facets_play<'py>(state: Obj<'py>, request: Obj<'py>) -> PyResult<Bound<'py, PyDict>> {
    let host = state.py().import("domains.evolution")?;
    let rt = state.get_item("evolution")?;
    host.call_method1("check_state", (&state,))?;
    Turn::bind(host, rt)?.play(request)
}

struct Turn<'py> {
    py: Python<'py>,
    host: Bound<'py, PyModule>,
    domain: Obj<'py>,
    rt: Obj<'py>,
    clock: Obj<'py>,
    start: i64,
    now: i64,
    target: i64,
    events: Bound<'py, PyList>,
    reason: Option<Obj<'py>>,
    switched: bool,
}

impl<'py> Turn<'py> {
    fn bind(host: Bound<'py, PyModule>, rt: Obj<'py>) -> PyResult<Self> {
        let py = rt.py();
        let domain = host.call_method1("_bind", (&rt,))?;
        let clock = host.call_method1("_clock", (&rt,))?;
        let start = rt
            .get_item("times")?
            .call_method1("get", (&clock, 0))?
            .extract()?;
        Ok(Self {
            py,
            host,
            domain,
            rt,
            clock,
            start,
            now: start,
            target: start,
            events: PyList::empty(py),
            reason: None,
            switched: false,
        })
    }

    fn finish(self) -> PyResult<Bound<'py, PyDict>> {
        self.domain.call_method0("check")?;
        let report = PyDict::new(self.py);
        report.set_item("clock", self.clock)?;
        report.set_item("from", self.start)?;
        report.set_item("actual_until", self.now)?;
        report.set_item("requested_until", self.target)?;
        report.set_item("interrupted", self.reason.is_some())?;
        report.set_item(
            "status",
            if self.reason.is_some() {
                "interrupted"
            } else {
                "settled"
            },
        )?;
        report.set_item("events", self.events)?;
        report.set_item("switch", self.switched)?;
        if let Some(reason) = self.reason {
            report.set_item("reason", reason)?;
        }
        Ok(report)
    }

    fn event(&self, data: &Obj<'py>) -> PyResult<Obj<'py>> {
        let axis = if self.clock.is_none() {
            self.rt.get_item("active")?
        } else {
            self.clock.clone()
        };
        let serials = self.rt.get_item("serials")?;
        let n = serials.call_method1("get", (&axis, 0))?.add(1)?;
        serials.set_item(&axis, &n)?;
        // Program events retain their own stable id, but still consume a serial.
        let event = PyDict::new(self.py);
        event.set_item("id", format!("{axis}:{n}"))?;
        event.set_item("clock", &self.clock)?;
        event.call_method1("update", (data,))?;
        self.events.append(&event)?;
        require(self.events.len() <= 4096, "演化事件超限")?;
        Ok(event.into_any())
    }

    fn pending(&self, who: &Obj<'py>, reason: Obj<'py>, choices: Obj<'py>) -> PyResult<()> {
        let item = [("reason", reason), ("choices", choices)].into_py_dict(self.py)?;
        let queue = self
            .rt
            .get_item("pending")?
            .call_method1("setdefault", (who, PyList::empty(self.py)))?;
        queue.call_method1("append", (item,))?;
        Ok(())
    }

    fn decision(&self, event: &Obj<'py>) -> PyResult<()> {
        if get(event, "decision")?.is_truthy()? {
            self.pending(
                &self.rt.get_item("active")?,
                event.get_item("reason")?,
                PyList::new(self.py, [ACK])?.into_any(),
            )?;
        }
        Ok(())
    }

    fn interrupt(&mut self) -> PyResult<bool> {
        let queue = waiting(&self.rt)?;
        if queue.is_truthy()? {
            self.reason = Some(queue.get_item(0)?.get_item("reason")?);
        }
        Ok(self.reason.is_some())
    }

    fn react(&self, incoming: &Bound<'py, PyList>) -> PyResult<()> {
        if incoming.is_empty()
            || self.clock.is_none()
            || !self.rt.get_item("programs")?.is_truthy()?
        {
            return Ok(());
        }
        let kwargs = [("incoming", incoming)].into_py_dict(self.py)?;
        let events = self.domain.call_method(
            "settle",
            (&self.rt, self.rt.get_item("graph")?),
            Some(&kwargs),
        )?;
        for event in events.try_iter()? {
            let event = event?;
            self.event(&event)?;
            self.decision(&event)?;
        }
        Ok(())
    }

    fn advance(&mut self, until: i64) -> PyResult<()> {
        let kwargs = [("until", until)].into_py_dict(self.py)?;
        let graph_events = self.domain.call_method(
            "settle",
            (&self.rt, self.rt.get_item("graph")?),
            Some(&kwargs),
        )?;
        let mut events = Vec::new();
        for event in graph_events.try_iter()? {
            let event = event?;
            self.decision(&event)?;
            events.push((event.get_item("at")?.extract::<i64>()?, event));
        }
        // The program may have stopped before the next scheduled delivery.
        self.now = self
            .rt
            .get_item("times")?
            .get_item(&self.clock)?
            .extract()?;
        if get(&self.rt, "jobs")?.is_truthy()? {
            let jobs = self
                .host
                .getattr("jobs")?
                .call_method1("advance", (&self.rt, &self.clock, self.now))?;
            for event in jobs.try_iter()? {
                let event = event?;
                events.push((event.get_item("at")?.extract::<i64>()?, event));
            }
        }
        events.sort_by_key(|(at, _)| *at);
        for (_, event) in events {
            self.event(&event)?;
        }
        Ok(())
    }

    fn run(&mut self, ticks: &Obj<'py>) -> PyResult<()> {
        let target = ticks.add(self.start)?;
        require(target.lt(LIMIT)?, "局部时钟溢出")?;
        self.target = target.extract()?;
        if self.target <= self.start {
            return Ok(());
        }
        let mut due = BTreeSet::from([self.target]);
        let mut queue = Vec::new();
        for task in self.rt.get_item("queue")?.try_iter()? {
            let task = task?;
            let at = if task.get_item("clock")?.eq(&self.clock)? {
                let at = task.get_item("at")?.extract::<i64>()?;
                if at <= self.target {
                    due.insert(at);
                }
                Some(at)
            } else {
                None
            };
            queue.push((at, task));
        }
        for until in due {
            if until <= self.now {
                continue;
            }
            self.advance(until)?;
            let first = self.events.len();
            for (_, task) in queue.iter().filter(|(at, _)| *at == Some(self.now)) {
                self.deliver(task)?;
            }
            if self.events.len() > first {
                queue.retain(|(at, _)| *at != Some(self.now));
                self.rt.set_item(
                    "queue",
                    PyList::new(self.py, queue.iter().map(|(_, task)| task))?,
                )?;
                self.react(&self.events.get_slice(first, self.events.len()))?;
            }
            if self.interrupt()? {
                break;
            }
        }
        Ok(())
    }
}
