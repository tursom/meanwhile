use crate::{actions::Claim, Engine, Plan, WorldStore};
use pyo3::{
    exceptions::{PyRuntimeError, PyValueError},
    prelude::*,
};
use std::{fs::File, io::BufReader, path::PathBuf};

fn error(e: crate::Error) -> PyErr {
    match e {
        crate::Error::Conflict(_) => ConflictError::new_err(e.to_string()),
        _ => PyValueError::new_err(e.to_string()),
    }
}
pyo3::create_exception!(meanwhile_native, ConflictError, PyRuntimeError);

#[pyclass(name = "World", module = "meanwhile_native")]
struct World(Option<Handle>);

// PyO3 guarantees exclusive access via PyRefMut. The connection is only used
// on its owner thread, but cyclic Python garbage may be dropped elsewhere.
struct Handle(std::thread::ThreadId, std::sync::Mutex<Engine>);
impl Handle {
    fn new(db: Engine) -> Self {
        Self(std::thread::current().id(), std::sync::Mutex::new(db))
    }
}
impl World {
    fn engine(&mut self) -> PyResult<&mut Engine> {
        let handle = self
            .0
            .as_mut()
            .ok_or_else(|| PyRuntimeError::new_err("closed world"))?;
        if handle.0 != std::thread::current().id() {
            return Err(PyRuntimeError::new_err("use a separate world per thread"));
        }
        handle
            .1
            .get_mut()
            .map_err(|_| PyRuntimeError::new_err("failed world"))
    }
}

#[pyclass(name = "Candidate", module = "meanwhile_native")]
struct Candidate(Option<crate::Candidate>);

#[pymethods]
impl Candidate {
    fn inputs(&self) -> PyResult<String> {
        let frame = self
            .0
            .as_ref()
            .ok_or_else(|| PyRuntimeError::new_err("candidate consumed"))?;
        Ok(frame.inputs().to_string())
    }
}

#[pymethods]
impl World {
    #[new]
    #[pyo3(signature=(path=None, *, create=false, mode=None))]
    fn new(
        py: Python<'_>,
        path: Option<PathBuf>,
        create: bool,
        mode: Option<String>,
    ) -> PyResult<Self> {
        if let Some(mode) = mode {
            if create {
                return Err(PyValueError::new_err("cannot combine mode and create"));
            }
            let path = path.ok_or_else(|| PyValueError::new_err("expected slot path"))?;
            return Ok(Self(Some(Handle::new(
                py.detach(move || Engine::open_slot(&path, &mode))
                    .map_err(error)?,
            ))));
        }
        let engine = match path {
            Some(p) => Engine::sqlite(p, create).map_err(error)?,
            None => Engine::memory(),
        };
        Ok(Self(Some(Handle::new(engine))))
    }
    #[cfg(feature = "lsm")]
    #[staticmethod]
    #[pyo3(signature=(path, backend, *, create=false))]
    fn lsm(py: Python<'_>, path: PathBuf, backend: &str, create: bool) -> PyResult<Self> {
        let kind = backend.parse().map_err(error)?;
        let db = py
            .detach(move || Engine::lsm(path, create, kind))
            .map_err(error)?;
        Ok(Self(Some(Handle::new(db))))
    }
    #[cfg(feature = "lsm")]
    fn flush_lsm(&mut self, py: Python<'_>) -> PyResult<()> {
        let db = self.engine()?;
        py.detach(move || db.flush_lsm()).map_err(error)
    }
    fn transaction(&mut self, py: Python<'_>, action: String) -> PyResult<()> {
        let db = self.engine()?;
        py.detach(move || db.transaction(&action)).map_err(error)
    }
    fn copy_lineage(
        &mut self,
        py: Python<'_>,
        mut source: PyRefMut<'_, World>,
        head: u64,
        identity: String,
    ) -> PyResult<()> {
        let db = self.engine()?;
        let src = source.engine()?;
        py.detach(move || db.copy_lineage(src, head, identity))
            .map_err(error)?;
        Ok(())
    }
    fn execute(&mut self, py: Python<'_>, command: String) -> PyResult<String> {
        let db = self.engine()?;
        py.detach(move || -> crate::Result<_> {
            Ok(serde_json::to_string(
                &db.execute(serde_json::from_str(&command)?)?,
            )?)
        })
        .map_err(error)
    }
    #[pyo3(signature=(intent, *, local_private=false))]
    fn begin(
        &mut self,
        py: Python<'_>,
        intent: String,
        local_private: bool,
    ) -> PyResult<Candidate> {
        let db = self.engine()?;
        let frame = py
            .detach(move || db.begin_mode(serde_json::from_str(&intent)?, local_private))
            .map_err(error)?;
        Ok(Candidate(Some(frame)))
    }
    #[pyo3(signature=(frame, outcome, preview, *, external_receipt=false))]
    fn settle(
        &mut self,
        py: Python<'_>,
        mut frame: PyRefMut<'_, Candidate>,
        outcome: String,
        preview: bool,
        external_receipt: bool,
    ) -> PyResult<String> {
        let db = self.engine()?;
        let mut original = frame
            .0
            .take()
            .ok_or_else(|| PyRuntimeError::new_err("candidate consumed"))?;
        original.external_receipt = external_receipt;
        py.detach(move || -> crate::Result<_> {
            let answer = db.settle(original, serde_json::from_str(&outcome)?, preview)?;
            Ok(answer.to_string())
        })
        .map_err(error)
    }
    fn import_file(&mut self, py: Python<'_>, path: PathBuf) -> PyResult<String> {
        let db = self.engine()?;
        py.detach(move || -> crate::Result<_> {
            Ok(serde_json::to_string(
                &db.import(BufReader::new(File::open(path)?))?,
            )?)
        })
        .map_err(error)
    }
    fn close(&mut self, py: Python<'_>) {
        let handle = self.0.take();
        py.detach(move || drop(handle));
    }
}

#[pyclass(name = "Plan", module = "meanwhile_native", frozen)]
struct Program(Plan);

#[pymethods]
impl Program {
    #[new]
    fn new(expr: &str) -> PyResult<Self> {
        let expr = serde_json::from_str(expr)
            .map_err(crate::Error::from)
            .map_err(error)?;
        Ok(Self(Plan::compile(&expr).map_err(PyValueError::new_err)?))
    }
    fn run(&self, values: &str) -> PyResult<String> {
        let values = serde_json::from_str(values)
            .map_err(crate::Error::from)
            .map_err(error)?;
        Ok(self
            .0
            .run(&values)
            .map_err(PyValueError::new_err)?
            .to_string())
    }
}

macro_rules! operator {
    ($name:ident, $run:path) => {
        #[pyfunction]
        fn $name(py: Python<'_>, input: String) -> PyResult<String> {
            py.detach(move || -> Result<String, String> {
                let request = serde_json::from_str(&input).map_err(|e| e.to_string())?;
                Ok($run(&request)?.to_string())
            })
            .map_err(PyValueError::new_err)
        }
    };
}
operator!(query, crate::query);
operator!(world_graph, crate::world_graph::run);
operator!(formula, crate::formula::run);
operator!(simulation, crate::simulation::run);
operator!(world_time, crate::time::run);
operator!(cognition, crate::cognition::run);
operator!(resources, crate::resources::run);
operator!(evolution, crate::evolution::run);
operator!(evolution_jobs, crate::jobs::run);
operator!(lifecycle, crate::life::run);

#[pyfunction]
fn validate_actions(
    writes: Vec<Claim>,
    scheduled: Vec<Claim>,
    reads: Vec<Claim>,
    forbidden: Vec<Claim>,
) -> PyResult<()> {
    crate::actions::validate(writes, scheduled, reads, forbidden).map_err(PyValueError::new_err)
}

#[pyfunction]
fn action_overlaps(manual: Vec<Claim>, targets: Vec<Claim>) -> Vec<Claim> {
    crate::actions::overlaps(manual, targets)
}

/// Copy a complete store to a new private staging path and return its verified SHA-256.
#[pyfunction]
fn copy_store(
    py: Python<'_>,
    source_path: PathBuf,
    target_path: PathBuf,
    source_backend: String,
    target_backend: String,
) -> PyResult<String> {
    py.detach(move || {
        crate::copy_store(&source_path, &target_path, &source_backend, &target_backend)
    })
    .map_err(error)
}

/// Verify a store and hash its ordered raw records, independent of the backend.
#[pyfunction]
fn store_digest(py: Python<'_>, path: PathBuf, backend: String) -> PyResult<String> {
    py.detach(move || crate::store_digest(&path, &backend))
        .map_err(error)
}

#[pymodule]
fn meanwhile_native(m: &Bound<'_, PyModule>) -> PyResult<()> {
    #[cfg(feature = "stage-timing")]
    m.add_function(wrap_pyfunction!(crate::stages::take_stages, m)?)?;
    m.add_class::<World>()?;
    m.add_class::<Candidate>()?;
    m.add_class::<Program>()?;
    m.add("SPLIT_REFS", true)?;
    m.add("ConflictError", m.py().get_type::<ConflictError>())?;
    m.add_function(wrap_pyfunction!(copy_store, m)?)?;
    m.add_function(wrap_pyfunction!(store_digest, m)?)?;
    m.add_function(wrap_pyfunction!(query, m)?)?;
    m.add_function(wrap_pyfunction!(world_graph, m)?)?;
    m.add_function(wrap_pyfunction!(formula, m)?)?;
    crate::rewrite::register(m)?;
    crate::turn::register(m)?;
    crate::building::register(m)?;
    crate::facets::register(m)?;
    crate::standard::register(m)?;
    m.add_function(wrap_pyfunction!(simulation, m)?)?;
    crate::simulation::register(m)?;
    crate::spatial::register(m)?;
    m.add_function(wrap_pyfunction!(world_time, m)?)?;
    m.add_function(wrap_pyfunction!(cognition, m)?)?;
    m.add_function(wrap_pyfunction!(resources, m)?)?;
    m.add_function(wrap_pyfunction!(evolution, m)?)?;
    m.add_function(wrap_pyfunction!(evolution_jobs, m)?)?;
    m.add_function(wrap_pyfunction!(lifecycle, m)?)?;
    m.add_function(wrap_pyfunction!(validate_actions, m)?)?;
    m.add_function(wrap_pyfunction!(action_overlaps, m)?)?;
    Ok(())
}
