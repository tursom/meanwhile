#![forbid(unsafe_code)]
//! Private subprocess for tools.v2_index_upgrade. No new Python or HTTP API.
use meanwhile_blueprint::{BlueprintDoc, CompiledPackSet};
use meanwhile_compiler::{
    compile_pack_set,
    migration::{inspect, Inspection},
};
use meanwhile_model::{ErrorCode, KernelError};
use meanwhile_runtime::rebuild_index_rows;
use meanwhile_store::{migration, BridgeSpec, ManageCommand, PersistentBackend, WorldStore};
use serde::Deserialize;
use serde_json::{json, Value};
use std::{collections::BTreeMap, io, path::PathBuf};

#[derive(Deserialize, Default)]
#[serde(default, deny_unknown_fields)]
struct Repairs {
    filters: BTreeMap<String, String>,
    rename_search: BTreeMap<String, String>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Job {
    docs: Vec<Value>,
    repairs: Option<Repairs>,
    workspace: Option<PathBuf>,
    #[serde(default)]
    bridges: Vec<BridgeSpec>,
    #[serde(default)]
    archives: Vec<String>,
}

fn invalid(message: impl ToString) -> KernelError {
    KernelError::new(ErrorCode::SchemaInvalid, message.to_string())
}

// Edit only rejected declarations and the search statements bound to them in
// the ORIGINAL dependency closure. No text replacement or swapping in a library.
fn repair(docs: &mut [Value], old: &Inspection, mut fixes: Repairs) -> Result<(), KernelError> {
    let mut renames = BTreeMap::new();
    for issue in &old.issues {
        let span = issue
            .span
            .as_ref()
            .ok_or_else(|| invalid("unlocated issue"))?;
        let owner = &span.pack_id;
        let doc = docs
            .iter_mut()
            .find(|d| d["pack"]["id"] == *owner)
            .ok_or_else(|| invalid("unknown package"))?;
        let parts: Vec<_> = span.rule.split('.').collect();
        match parts.as_slice() {
            ["indexes", name, "where"] => {
                let key = format!("{owner}.{name}");
                let expr = fixes
                    .filters
                    .remove(&key)
                    .ok_or_else(|| invalid(format!("missing filter for {key}")))?;
                doc["indexes"][*name]["where"] = Value::String(expr);
            }
            ["search_indexes", name] => {
                let key = format!("{owner}.{name}");
                let next = fixes
                    .rename_search
                    .remove(&key)
                    .ok_or_else(|| invalid(format!("missing search rename for {key}")))?;
                let indexes = doc["search_indexes"]
                    .as_object_mut()
                    .ok_or_else(|| invalid("missing search indexes"))?;
                let spec = indexes
                    .remove(*name)
                    .ok_or_else(|| invalid("missing index"))?;
                if indexes.insert(next.clone(), spec).is_some() {
                    return Err(invalid("search name in use"));
                }
                renames.insert(key, format!("{owner}.{next}"));
            }
            _ => return Err(issue.clone()),
        }
    }
    if !fixes.filters.is_empty() || !fixes.rename_search.is_empty() {
        return Err(invalid("unused index repair"));
    }
    let mut bindings = vec![];
    for doc in docs.iter_mut() {
        let owner = doc["pack"]["id"]
            .as_str()
            .ok_or_else(|| invalid("missing pack id"))?
            .to_owned();
        for section in ["queries", "views"] {
            let Some(items) = doc.get_mut(section).and_then(Value::as_object_mut) else {
                continue;
            };
            for item in items.values_mut() {
                for stmt in item["body"]
                    .as_array_mut()
                    .ok_or_else(|| invalid("missing query body"))?
                {
                    if matches!(stmt["op"].as_str(), Some("text_search" | "semantic_search")) {
                        let index = stmt["index"]
                            .as_str()
                            .ok_or_else(|| invalid("missing index"))?
                            .to_owned();
                        let full = &old.searches[&(owner.clone(), index.clone())];
                        if let Some(new) = renames.get(full) {
                            stmt["index"] = Value::String(new.clone());
                        } else {
                            bindings.push(((owner.clone(), index), full));
                        }
                    }
                }
            }
        }
    }
    let new = inspect(&parse(docs)?)?;
    if bindings
        .iter()
        .any(|(key, full)| new.searches.get(key) != Some(*full))
    {
        return Err(invalid("rename would shadow another search index"));
    }
    Ok(())
}

fn parse(docs: &[Value]) -> Result<Vec<BlueprintDoc>, KernelError> {
    docs.iter()
        .map(|d| serde_json::from_value(d.clone()).map_err(invalid))
        .collect()
}

fn workspace(
    job: &Job,
    path: &std::path::Path,
    inspection: &Inspection,
    new: Option<&CompiledPackSet>,
) -> Result<Value, KernelError> {
    let uri = |name: &str| format!("sqlite:{}", path.join(name).display());
    let store = uri("store");
    let old = &inspection.legacy;
    // A proposed repair can never authenticate the source lock.
    let current = new.filter(|_| inspection.issues.is_empty());
    let report = migration::inspect_copy(&store, old, current, &job.bridges)?;
    let before = if report.legacy {
        old
    } else {
        new.ok_or_else(|| invalid("missing lock"))?
    };
    let convert =
        |input: &str, output: &str, info: &migration::Report| -> Result<(), KernelError> {
            if let Some(target) = new.filter(|_| info.needs_upgrade()) {
                migration::rebuild_copy(
                    input,
                    output,
                    before,
                    target,
                    &job.bridges,
                    &|s, e, c, rows| rebuild_index_rows(target, s, e, c, rows),
                )?;
            }
            Ok(())
        };
    convert(&store, &uri("new-store"), &report)?;
    let mut archives = BTreeMap::new();
    for name in &job.archives {
        if name.len() != 64 || !name.bytes().all(|b| b.is_ascii_hexdigit()) {
            return Err(invalid("invalid archive"));
        }
        let input = uri(&format!("unpacked-{name}"));
        let output = uri(&format!("converted-{name}"));
        migration::unpack_copy(
            &path.join(name).display().to_string(),
            &input,
            before,
            &job.bridges,
        )?;
        let info = migration::inspect_copy(&input, old, current, &job.bridges)?;
        convert(&input, &output, &info)?;
        if let Some(target) = new.filter(|_| info.needs_upgrade()) {
            let db = PersistentBackend::open(&output, target, job.bridges.clone())?;
            let archive_path = path.join(format!("new-{name}")).display().to_string();
            db.manage(ManageCommand::Archive {
                archive_path: archive_path.clone(),
            })?;
            let verify = uri(&format!("verify-{name}"));
            db.manage(ManageCommand::Restore {
                archive_path,
                target_uri: verify.clone(),
            })?;
            migration::inspect_copy(&verify, target, Some(target), &job.bridges)?;
        }
        archives.insert(name, info);
    }
    Ok(json!({"store":report, "archives":archives}))
}

fn run() -> Result<Value, KernelError> {
    let mut job: Job = serde_json::from_reader(io::stdin().lock()).map_err(invalid)?;
    let old = inspect(&parse(&job.docs)?)?;
    let ready = old.issues.is_empty() || job.repairs.is_some();
    if let Some(fixes) = job.repairs.take() {
        repair(&mut job.docs, &old, fixes)?;
    }
    let new = if ready {
        Some(compile_pack_set(&parse(&job.docs)?).map_err(|mut errors| errors.remove(0))?)
    } else {
        None
    };
    let history = job
        .workspace
        .as_ref()
        .map(|path| workspace(&job, path, &old, new.as_deref()))
        .transpose();
    let history = match history {
        Ok(value) => value,
        Err(error) => return Ok(json!({"issues":old.issues, "error":error})),
    };
    Ok(
        json!({"issues":old.issues, "docs":job.docs, "ready":ready, "history":history,
              "target_digest":new.map(|p| p.pack_digest)}),
    )
}

fn main() {
    println!("{}", run().unwrap_or_else(|e| json!({"error":e})));
}
