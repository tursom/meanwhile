#![forbid(unsafe_code)]
//! Optional Runtime companion for the standalone compiler's `mwc verify`.
//! No Python interpreter, extension entry point or deployment workspace.
#[path = "verify/model.rs"]
mod model;
#[path = "../../../runtime/examples/verification/mod.rs"]
mod search;
#[allow(dead_code)]
#[path = "../../../compiler/src/bin/mwc/source.rs"]
mod source;

use serde_json::{json, Value};
use source::Source;
use std::{env, path::PathBuf, process::ExitCode};

const USAGE: &str = "Usage: mwc verify FILE [--dep FILE ...] [--model NAME] [--max-states N] [--max-transitions N] [--max-bindings N]";

fn run() -> Result<Value, String> {
    let mut file = None;
    let mut deps = Vec::new();
    let mut selected = None;
    let mut max_states = 1024;
    let mut max_transitions = 100_000;
    let mut max_bindings = 1_000_000;
    let mut args = env::args_os().skip(1);
    while let Some(arg) = args.next() {
        let number = |s: Option<std::ffi::OsString>| {
            s.and_then(|s| s.to_str()?.parse::<usize>().ok())
                .filter(|n| *n > 0)
                .ok_or_else(|| format!("{} requires a positive integer", arg.to_string_lossy()))
        };
        match arg.to_str() {
            Some("--dep" | "--dependency") => {
                deps.push(Source::select(&PathBuf::from(args.next().ok_or(USAGE)?))?)
            }
            Some("--model") if selected.is_none() => {
                selected = Some(
                    args.next()
                        .and_then(|s| s.into_string().ok())
                        .ok_or(USAGE)?,
                )
            }
            Some("--max-states") => max_states = number(args.next())?,
            Some("--max-transitions") => max_transitions = number(args.next())?,
            Some("--max-bindings") => max_bindings = number(args.next())?,
            Some(s) if s.starts_with('-') && s != "-" => return Err(USAGE.into()),
            _ if file.is_none() => file = Some(PathBuf::from(arg)),
            _ => return Err(USAGE.into()),
        }
    }
    let source = Source::select(&file.ok_or(USAGE)?)?;
    let (doc, mut models) = source.load_models().map_err(|e| source.report(e))?;
    if models.is_empty() {
        return Err("expected a top-level verify declaration".into());
    }
    let init = doc
        .locations
        .contains_key("initializers")
        .then(|| format!("{}.Initialize", doc.id()));
    let mut docs = deps
        .iter()
        .map(|s| s.load().map_err(|e| s.report(e)))
        .collect::<Result<Vec<_>, _>>()?;
    docs.push(doc);
    let plan = meanwhile_compiler::verification::compile(&docs, &mut models)
        .map_err(|(index, e)| deps.get(index).unwrap_or(&source).report(e))?;
    if let Some(name) = selected {
        models.retain(|model| model.name == name);
        if models.is_empty() {
            return Err(format!("unknown verification model: {name}"));
        }
    }
    let mut results = Vec::new();
    let mut status = "PASS";
    for spec in models {
        let model = model::Verification {
            plan: &plan,
            spec: &spec,
            init: init.as_deref(),
            max_bindings,
        };
        let report = model.run(max_states, max_transitions);
        if report.status == "FAIL" || status == "PASS" {
            status = report.status;
        }
        let mut value = json!(report);
        value["model"] = json!(spec.name);
        results.push(value);
    }
    Ok(json!({"status":status, "models": results}))
}

fn main() -> ExitCode {
    if env::args_os()
        .nth(1)
        .is_some_and(|s| s == "--help" || s == "-h")
    {
        println!("{USAGE}");
        return ExitCode::SUCCESS;
    }
    let report = run()
        .unwrap_or_else(|reason| json!({"status":"INCONCLUSIVE", "reason":reason, "models":[]}));
    println!("{report:#}");
    match report["status"].as_str() {
        Some("PASS") => ExitCode::SUCCESS,
        Some("FAIL") => ExitCode::FAILURE,
        _ => ExitCode::from(2),
    }
}
