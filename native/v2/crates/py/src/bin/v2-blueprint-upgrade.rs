#![forbid(unsafe_code)]
//! Private helper for tools.v2_blueprint_upgrade. Its working directory is a
//! disposable workspace copy. Only the Python caller publishes the result.
use meanwhile_blueprint::{BlueprintDoc, CompiledPackSet};
use meanwhile_compiler::compile_pack_set;
use meanwhile_model::{ErrorCode, KernelError};
use meanwhile_store::{
    migration, BlueprintLock, BridgeSpec, ManageCommand, PersistentBackend, WorldStore,
};
use serde::Deserialize;
use serde_json::{json, Value};
use std::{collections::BTreeMap, fs, io};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Job {
    docs: Vec<Value>,
    bridges: Vec<BridgeSpec>,
    backend: String,
    archives: Vec<String>,
}

fn invalid(reason: &str) -> KernelError {
    KernelError::new(ErrorCode::SchemaInvalid, reason)
}

fn genesis(raw: &[Value], packs: &CompiledPackSet) -> Result<BlueprintLock, KernelError> {
    // A typed round trip would materialize defaults and change document IDs.
    let mut sorted = BTreeMap::new();
    for doc in raw {
        let id = doc["pack"]["id"].as_str().ok_or_else(|| invalid("id"))?;
        let text = serde_json::to_string(doc).map_err(|_| invalid("document encoding"))?;
        if sorted.insert(id.to_owned(), text).is_some() {
            return Err(invalid("duplicate pack"));
        }
    }
    let (roots, docs) = sorted.into_iter().unzip();
    Ok(BlueprintLock {
        docs,
        roots,
        layout: packs.comp_by_name.clone(),
        enum_layout: BlueprintLock::enum_layout_for(packs, None),
        digest: packs.pack_digest,
        inherited: false,
    })
}

fn run() -> Result<Value, KernelError> {
    let job: Job = serde_json::from_reader(io::stdin().lock()).map_err(|_| invalid("job"))?;
    if !matches!(job.backend.as_str(), "sqlite" | "blobdb") {
        return Err(invalid("backend"));
    }
    let typed: Vec<BlueprintDoc> = job
        .docs
        .iter()
        .cloned()
        .map(serde_json::from_value)
        .collect::<Result<_, _>>()
        .map_err(|_| invalid("document"))?;
    let packs = compile_pack_set(&typed)
        .map_err(|_| KernelError::new(ErrorCode::CompileError, "invalid genesis documents"))?;
    let lock = genesis(&job.docs, &packs)?;
    let convert = |input: &str, output: &str| {
        migration::convert_indexed_copy(
            input,
            output,
            &packs,
            &job.bridges,
            lock.clone(),
            &|snapshot, entity, components, rows| {
                meanwhile_runtime::rebuild_index_rows(&packs, snapshot, entity, components, rows)
            },
        )
    };
    let open =
        |uri: &str| PersistentBackend::open_locked(uri, &packs, job.bridges.clone(), lock.clone());
    let output = format!("{}:new-store", job.backend);
    let store = convert(&format!("{}:store", job.backend), &output)?;
    open(&output)?.manage(ManageCommand::ListBranches)?;
    let mut archives = BTreeMap::new();
    for name in job.archives {
        if name.len() != 64 || !name.bytes().all(|b| b.is_ascii_hexdigit()) {
            return Err(invalid("archive name"));
        }
        // The archive may predate every current branch head. Unpack using
        // config/3 and the original lock, then convert its own entire history.
        let unpacked = format!("unpacked-{name}");
        let converted = format!("converted-{name}");
        let input = format!("sqlite:{unpacked}");
        let output = format!("sqlite:{converted}");
        migration::unpack_copy(&name, &input, &packs, &job.bridges)?;
        let report = convert(&input, &output)?;
        open(&output)?.manage(ManageCommand::Archive {
            archive_path: format!("new-{name}"),
        })?;
        // Both scratch stores were exclusively created by this job. Bound
        // uncompressed archive space to one pair, even for many backups.
        for scratch in [unpacked, converted] {
            fs::remove_file(scratch).map_err(|_| {
                KernelError::new(ErrorCode::InternalError, "cannot remove scratch store")
            })?;
        }
        archives.insert(name, report);
    }
    Ok(json!({"store":store, "archives":archives, "digest":packs.pack_digest, "roots":lock.roots}))
}

fn main() {
    // Never expose blueprint, private graph or credential data in diagnostics.
    println!("{}", run().unwrap_or_else(|e| json!({"error":e.code})));
}
