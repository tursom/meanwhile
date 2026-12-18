#![forbid(unsafe_code)]
//! MsgPack is decoded, executed and encoded entirely outside the GIL.
use meanwhile_blueprint::{BlueprintDoc, CompiledPackSet};
use meanwhile_compiler::PlanCache;
use meanwhile_model::{ErrorCode, KernelError, NodeId, ScopeId};
use meanwhile_runtime::{OperatorRegistry, ResumePayload, ResumeRequest, RuntimeEngine};
use meanwhile_store::{BridgeSpec, MemoryBackend, PersistentBackend, WorldStore};
use pyo3::{
    create_exception,
    exceptions::PyException,
    prelude::*,
    types::{PyBytes, PyDict},
};
use serde::{de::DeserializeOwned, Deserialize, Serialize};
use std::{
    collections::{BTreeMap, BTreeSet},
    io::Cursor,
    sync::{Arc, LazyLock},
};

mod bootstrap;

create_exception!(meanwhile_v2, MeanwhileNativeError, PyException);
static PLANS: LazyLock<Arc<PlanCache>> = LazyLock::new(|| Arc::new(PlanCache::new(64)));
type ResultOf<T> = Result<T, KernelError>;

fn native_error(py: Python<'_>, err: KernelError, write: bool) -> PyErr {
    let exc = MeanwhileNativeError::new_err(err.message.clone());
    let attach = || -> PyResult<()> {
        let value = exc.value(py);
        let code = serde_json::to_value(err.code).unwrap_or_default();
        value.setattr("code", code.as_str().unwrap_or("INTERNAL_ERROR"))?;
        value.setattr("detail", err.message)?;
        let span = err
            .span
            .map(|s| -> PyResult<_> {
                let dict = PyDict::new(py);
                dict.set_item("pack_id", s.pack_id)?;
                dict.set_item("rule", s.rule)?;
                dict.set_item("line", s.line)?;
                dict.set_item("col", s.col)?;
                Ok(dict)
            })
            .transpose()?;
        value.setattr("span", span)?;
        // A storage failure can occur after publication. Never advise a blind retry.
        let uncertain = write
            && matches!(
                err.code,
                ErrorCode::StorageCorrupt | ErrorCode::InternalError
            );
        value.setattr("written", (!uncertain).then_some(false))
    };
    attach().err().unwrap_or(exc)
}
fn invalid(msg: impl Into<String>) -> KernelError {
    KernelError::new(ErrorCode::SchemaInvalid, msg.into())
}
fn decode<T: DeserializeOwned>(bytes: &[u8]) -> ResultOf<T> {
    let mut de = rmp_serde::Deserializer::new(Cursor::new(bytes));
    de.set_max_depth(128);
    let result = T::deserialize(&mut de).map_err(|e| invalid(e.to_string()))?;
    if de.position() != bytes.len() as u64 {
        return Err(invalid("trailing MsgPack input"));
    }
    Ok(result)
}
fn encode<T: Serialize>(value: &T) -> ResultOf<Vec<u8>> {
    rmp_serde::to_vec_named(value)
        .map_err(|e| KernelError::new(ErrorCode::InternalError, e.to_string()))
}
fn call<'py>(
    py: Python<'py>,
    write: bool,
    run: impl FnOnce() -> ResultOf<Vec<u8>> + Send,
) -> PyResult<Bound<'py, PyBytes>> {
    py.detach(run)
        .map(|data| PyBytes::new(py, &data))
        .map_err(|e| native_error(py, e, write))
}
fn compile(docs: &[BlueprintDoc]) -> ResultOf<Arc<CompiledPackSet>> {
    PLANS.get_or_compile(docs).map_err(|errors| {
        errors
            .into_iter()
            .next()
            .unwrap_or_else(|| invalid("compilation failed"))
    })
}

#[pyfunction]
fn compile_blueprint<'py>(py: Python<'py>, docs_msgpack: &[u8]) -> PyResult<Bound<'py, PyBytes>> {
    call(py, false, || {
        let docs: Vec<BlueprintDoc> = decode(docs_msgpack)?;
        let packs = compile(&docs)?;
        let schemas: BTreeMap<_, _> = packs
            .comp_by_name
            .iter()
            .map(|(name, id)| {
                (
                    name,
                    serde_json::json!({"id":id,"schema":packs.comp_schemas[id]}),
                )
            })
            .collect();
        let actions: BTreeMap<_, _> = packs
            .actions
            .iter()
            .map(|(name, a)| {
                (
                    name,
                    serde_json::json!({"params":a.params,"required_perm":a.required_perm}),
                )
            })
            .collect();
        let queries: BTreeMap<_, _> = packs
            .queries
            .iter()
            .map(|(name, q)| (name, &q.params))
            .collect();
        let views: BTreeMap<_, _> = packs
            .views
            .iter()
            .map(|(name, v)| (name, &v.params))
            .collect();
        encode(
            &serde_json::json!({"pack_digest":packs.pack_digest,"schemas":schemas,"ops":{"actions":actions,"queries":queries},"views":views}),
        )
    })
}

#[derive(Deserialize, Default)]
#[serde(default, deny_unknown_fields)]
struct Options {
    docs: Vec<BlueprintDoc>,
    bridges: Vec<BridgeSpec>,
    initial_nodes: BTreeMap<ScopeId, BTreeSet<NodeId>>,
    initial_components: BTreeMap<ScopeId, BTreeMap<NodeId, bootstrap::Components>>,
    initial_edges: BTreeMap<ScopeId, BTreeMap<meanwhile_model::EdgeId, bootstrap::Link>>,
    initial_bindings: BTreeMap<String, bootstrap::Binding>,
    binding_keys: BTreeSet<String>,
}
enum Backend {
    Memory(Box<MemoryBackend>),
    Persistent(PersistentBackend),
}
impl Backend {
    fn as_ref(&self) -> &dyn WorldStore {
        match self {
            Self::Memory(db) => db.as_ref(),
            Self::Persistent(db) => db,
        }
    }
    fn write<T: DeserializeOwned>(
        &self,
        bytes: &[u8],
        run: impl FnOnce(&dyn WorldStore, T) -> ResultOf<Vec<u8>>,
    ) -> ResultOf<Vec<u8>> {
        // The local host may wrap the normal request in a MsgPack fixarray
        // [write_limit, request]. No write DTO itself has arity two.
        if bytes.first() == Some(&0x92) {
            let (limit, req): (u64, T) = decode(bytes)?;
            let Self::Persistent(db) = self else {
                return Err(invalid("disk quota requires a persistent store"));
            };
            run(&db.with_write_limit(limit), req)
        } else {
            run(self.as_ref(), decode(bytes)?)
        }
    }
}
#[pyclass(frozen, module = "meanwhile_v2")]
struct StoreHandle {
    store: Backend,
    packs: Arc<CompiledPackSet>,
    runtime: RuntimeEngine,
}
impl StoreHandle {
    fn open(uri: &str, mut options: Options) -> ResultOf<Self> {
        let packs = compile(&options.docs)?;
        if options.initial_nodes.values().any(BTreeSet::is_empty) {
            return Err(invalid("empty initial node set"));
        }
        let bridges = std::mem::take(&mut options.bridges);
        let store = match uri {
            "memory" | "memory:" | "memory://" => {
                Backend::Memory(Box::new(MemoryBackend::new(&packs, bridges)))
            }
            _ => Backend::Persistent(PersistentBackend::open(uri, &packs, bridges)?),
        };
        let protected = options.bootstrap(store.as_ref(), &packs)?;
        Ok(Self {
            store,
            packs,
            runtime: RuntimeEngine::new(PLANS.clone(), OperatorRegistry::with_builtins())
                .with_protected_entities(protected),
        })
    }
}
#[pyfunction]
fn open_store(py: Python<'_>, uri: &str, options_msgpack: &[u8]) -> PyResult<StoreHandle> {
    py.detach(|| StoreHandle::open(uri, decode(options_msgpack)?))
        .map_err(|e| native_error(py, e, true))
}
#[pyfunction]
fn apply<'py>(
    py: Python<'py>,
    store: &StoreHandle,
    req_msgpack: &[u8],
) -> PyResult<Bound<'py, PyBytes>> {
    call(py, true, || {
        store.store.write(req_msgpack, |db, req| {
            encode(&store.runtime.apply(db, &store.packs, req)?)
        })
    })
}
#[pyfunction]
fn query<'py>(
    py: Python<'py>,
    store: &StoreHandle,
    req_msgpack: &[u8],
) -> PyResult<Bound<'py, PyBytes>> {
    call(py, false, || {
        encode(
            &store
                .runtime
                .query(store.store.as_ref(), &store.packs, decode(req_msgpack)?)?,
        )
    })
}
#[pyfunction]
fn resume<'py>(
    py: Python<'py>,
    store: &StoreHandle,
    req_msgpack: &[u8],
) -> PyResult<Bound<'py, PyBytes>> {
    call(py, true, || {
        store
            .store
            .write(req_msgpack, |db, req: ResumeRequest| match req.payload {
                ResumePayload::BarrierReplies { .. } => {
                    encode(&store.runtime.resume_apply(db, &store.packs, req)?)
                }
                ResumePayload::Overlays { .. } | ResumePayload::Search { .. } => {
                    encode(&store.runtime.resume_query(db, &store.packs, req)?)
                }
            })
    })
}
#[pyfunction]
fn manage<'py>(
    py: Python<'py>,
    store: &StoreHandle,
    req_msgpack: &[u8],
) -> PyResult<Bound<'py, PyBytes>> {
    call(py, true, || {
        store
            .store
            .write(req_msgpack, |db, cmd| encode(&db.manage(cmd)?))
    })
}
#[pymodule]
fn meanwhile_v2(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add(
        "MeanwhileNativeError",
        m.py().get_type::<MeanwhileNativeError>(),
    )?;
    m.add_class::<StoreHandle>()?;
    m.add_function(wrap_pyfunction!(compile_blueprint, m)?)?;
    m.add_function(wrap_pyfunction!(open_store, m)?)?;
    m.add_function(wrap_pyfunction!(apply, m)?)?;
    m.add_function(wrap_pyfunction!(query, m)?)?;
    m.add_function(wrap_pyfunction!(resume, m)?)?;
    m.add_function(wrap_pyfunction!(manage, m)?)
}
