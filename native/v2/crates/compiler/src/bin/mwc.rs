#![forbid(unsafe_code)]
//! Standalone MW authoring CLI. Does not link a Python interpreter or a world store.
#[path = "mwc/inspect.rs"]
mod inspect;

use meanwhile_blueprint::{
    compiled_summary,
    mw::{self, Diagnostic, Document},
};
use meanwhile_compiler::compile_mw;
use std::{
    env,
    ffi::OsString,
    fs,
    io::{self, BufRead, Read},
    path::{Path, PathBuf},
    process::ExitCode,
};

const USAGE: &str = "Usage: mwc export FILE
       mwc check FILE [--dep FILE ...] [--summary]
       mwc inspect FILE --field Component.field [--dep FILE ...]
       mwc diagram FILE --field Component.field [--dep FILE ...]
       mwc syntax FILE
       mwc export --packs DIR
       mwc check --packs DIR [--summary]
       mwc FILE [--check] [--dep FILE ...]

Use - for an MW buffer on stdin. Dependencies may be MW, YAML or JSON.
inspect prints JSON facts; diagram prints a candidate Mermaid flowchart.
Select a local closed enum field (also accepted positionally after FILE).";

fn main() -> ExitCode {
    match run(env::args_os().skip(1)) {
        Ok(()) => ExitCode::SUCCESS,
        Err(message) => {
            eprintln!("{message}");
            ExitCode::FAILURE
        }
    }
}

fn read(path: &Path) -> Result<String, String> {
    let result = if path == Path::new("-") {
        let mut source = String::new();
        io::stdin().read_to_string(&mut source).map(|_| source)
    } else {
        fs::read_to_string(path)
    };
    result.map_err(|e| format!("{}: {e}", path.display()))
}

fn directories(root: &Path) -> io::Result<Vec<PathBuf>> {
    let mut dirs = Vec::new();
    for entry in fs::read_dir(root)? {
        let path = entry?.path();
        if path.is_dir() {
            dirs.push(path);
        }
    }
    dirs.sort();
    Ok(dirs)
}

// Resolve the entire tree before parsing, so a duplicate source cannot silently
// win by extension, path order or an error in some unrelated package.
fn discover(root: &Path) -> Result<Vec<PathBuf>, String> {
    let dirs = |path: &Path| directories(path).map_err(|e| format!("{}: {e}", path.display()));
    let mut paths = Vec::new();
    for group in dirs(root)? {
        for package in dirs(&group)? {
            let mw = package.join("blueprint.mw");
            let yaml = package.join("blueprint.yaml");
            match (mw.is_file(), yaml.is_file()) {
                (true, true) => {
                    return Err(format!(
                        "{}: cannot contain both blueprint.yaml and blueprint.mw",
                        package.display()
                    ))
                }
                (true, false) => paths.push(mw),
                (false, true) => paths.push(yaml),
                _ => {}
            }
        }
    }
    Ok(paths)
}

fn load(path: &Path) -> Result<Document, String> {
    let format = path.extension().and_then(|s| s.to_str()).unwrap_or("yaml");
    Document::from_source(&read(path)?, format).map_err(|e| format!("{}:{e}", path.display()))
}

fn run(mut args: impl Iterator<Item = OsString>) -> Result<(), String> {
    let mut command = None;
    let mut file = None;
    let mut field = None;
    let mut deps = Vec::new();
    let mut summary = false;
    let mut library = false;
    while let Some(arg) = args.next() {
        match arg.to_str() {
            Some("--help" | "-h") => {
                println!("{USAGE}");
                return Ok(());
            }
            Some("--version") => {
                println!("mwc {}", env!("CARGO_PKG_VERSION"));
                return Ok(());
            }
            Some("--sdk") if command.is_none() && file.is_none() => {
                let op = args.next().ok_or(USAGE)?;
                if args.next().is_some() {
                    return Err(USAGE.into());
                }
                return sdk(op.to_str().ok_or(USAGE)?);
            }
            Some(cmd @ ("export" | "check" | "syntax" | "inspect" | "diagram"))
                if command.is_none() && file.is_none() =>
            {
                command = Some(cmd.to_owned())
            }
            Some("--field") if field.is_none() => {
                field = Some(
                    args.next()
                        .and_then(|s| s.into_string().ok())
                        .ok_or("expected Component.field")?,
                );
            }
            Some("--check") if command.is_none() => command = Some("check".into()),
            Some("--dep" | "--dependency") => deps.push(PathBuf::from(
                args.next().ok_or("missing dependency filename")?,
            )),
            Some("--summary") => summary = true,
            Some("--packs") => library = true,
            Some(s) if s.starts_with('-') && s != "-" => {
                return Err(format!("unknown option: {s}\n{USAGE}"))
            }
            _ if file.is_none() => file = Some(PathBuf::from(arg)),
            Some(s)
                if matches!(command.as_deref(), Some("inspect" | "diagram")) && field.is_none() =>
            {
                field = Some(s.to_owned())
            }
            _ => return Err(USAGE.into()),
        }
    }
    let file = file.ok_or(USAGE)?;
    let command = command.as_deref().unwrap_or("export");
    let analyze = matches!(command, "inspect" | "diagram");
    if analyze != field.is_some() || (analyze && library) {
        return Err(USAGE.into());
    }
    if command != "check" && (summary || (!analyze && !deps.is_empty())) {
        return Err("--summary requires check; --dep requires check, inspect or diagram".into());
    }
    if library {
        if command == "syntax" || !deps.is_empty() {
            return Err(USAGE.into());
        }
        let paths = discover(&file)?;
        let docs = paths
            .iter()
            .map(|p| load(p))
            .collect::<Result<Vec<_>, _>>()?;
        let report = |(i, e): (usize, Diagnostic)| format!("{}:{e}", paths[i].display());
        if command == "export" {
            mw::check_calls(&docs).map_err(report)?;
            println!(
                "[{}]",
                docs.iter()
                    .map(Document::json)
                    .collect::<Vec<_>>()
                    .join(",")
            );
        } else {
            if docs.is_empty() {
                return Err("no blueprints found".into());
            }
            let packs = compile_mw(&docs).map_err(report)?;
            if summary {
                println!("{}", compiled_summary(&packs));
            }
        }
        return Ok(());
    }
    let source = read(&file)?;
    if command == "syntax" {
        let errors = mw::syntax_diagnostics(&source);
        if errors.is_empty() {
            return Ok(());
        }
        return Err(errors
            .iter()
            .map(|e| format!("{}:{e}", file.display()))
            .collect::<Vec<_>>()
            .join("\n"));
    }
    let main = mw::parse(&source).map_err(|e| format!("{}:{e}", file.display()))?;
    if command == "export" {
        println!("{:#}", main.doc);
        return Ok(());
    }
    let mut docs = deps
        .iter()
        .map(|p| load(p))
        .collect::<Result<Vec<_>, _>>()?;
    docs.push(main);
    let packs = compile_mw(&docs)
        .map_err(|(index, e)| format!("{}:{e}", deps.get(index).unwrap_or(&file).display()))?;
    if let Some(field) = field {
        let main = &docs[deps.len()];
        let output = inspect::render(main, &packs, &field, command == "diagram")
            .map_err(|e| format!("{}: {e}", file.display()))?;
        println!("{output}");
    } else if summary {
        println!("{}", compiled_summary(&packs));
    }
    Ok(())
}

// Private, batched JSON-lines adapter for the SDK. Only the SDK sees side tables;
// source paths stay with the caller, and no file names or code are executed here.
fn sdk(op: &str) -> Result<(), String> {
    let report = |(i, error): (usize, Diagnostic)| format!("[{i},{}]", error.json());
    let mut docs = Vec::new();
    for (i, line) in io::stdin().lock().lines().enumerate() {
        let line = line.map_err(|e| e.to_string())?;
        docs.push(Document::from_authoring_json(&line).map_err(|e| report((i, e)))?);
    }
    match op {
        "parse" => {
            for doc in docs {
                println!("{}", doc.authoring_json());
            }
        }
        "compile" => {
            let packs = compile_mw(&docs).map_err(report)?;
            println!("{}", compiled_summary(&packs));
        }
        "calls" => mw::check_calls(&docs).map_err(report)?,
        _ => return Err(USAGE.into()),
    }
    Ok(())
}
