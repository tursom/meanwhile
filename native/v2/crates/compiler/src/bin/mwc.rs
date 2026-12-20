#![forbid(unsafe_code)]
//! Standalone MW authoring CLI. Does not link a Python interpreter or a world store.
#[path = "mwc/inspect.rs"]
mod inspect;
#[path = "mwc/source.rs"]
mod source;
use source::{discover, Source};

use meanwhile_blueprint::{
    compiled_summary,
    mw::{self, Diagnostic, Document, Span},
    package::SourcePaths,
};
use meanwhile_compiler::compile_mw;
use std::{
    env,
    ffi::OsString,
    io::{self, BufRead},
    path::PathBuf,
    process::ExitCode,
};

const USAGE: &str = "Usage: mwc export FILE
       mwc check FILE [--dep FILE ...] [--summary]
       mwc verify FILE [--dep FILE ...] [--model NAME] [--max-states N] [--max-transitions N] [--max-bindings N]
       mwc inspect FILE --field Component.field [--dep FILE ...]
       mwc diagram FILE --field Component.field [--dep FILE ...]
       mwc syntax FILE
       mwc export --packs DIR
       mwc check --packs DIR [--summary]
       mwc FILE [--check] [--dep FILE ...]

FILE may be a package directory, pack.toml, a member .mw or a standalone MW file.
Use - for a standalone MW buffer on stdin. Dependencies may be packages, MW, YAML or JSON.
syntax checks just one member. Other operations resolve its whole package.
inspect prints JSON facts; diagram prints a candidate Mermaid flowchart.
Select a local closed enum field (also accepted positionally after FILE).";

fn main() -> ExitCode {
    let mut args = env::args_os().skip(1).peekable();
    if args.peek().is_some_and(|arg| arg == "verify") {
        // The standalone compiler must not link the Runtime or Store. Only
        // launch the explicitly installed companion next to this executable.
        let result = env::current_exe().and_then(|exe| {
            let helper = exe.with_file_name(format!("mwc-verify{}", env::consts::EXE_SUFFIX));
            std::process::Command::new(helper)
                .args(args.skip(1))
                .status()
        });
        return match result {
            Ok(status) => ExitCode::from(match status.code() {
                Some(0) => 0,
                Some(1) => 1,
                _ => 2,
            }),
            Err(e) => {
                eprintln!("mwc verify requires mwc-verify alongside mwc: {e}");
                ExitCode::from(2)
            }
        };
    }
    match run(args) {
        Ok(()) => ExitCode::SUCCESS,
        Err(message) => {
            eprintln!("{message}");
            ExitCode::FAILURE
        }
    }
}

fn load(source: &Source) -> Result<Document, String> {
    source.load().map_err(|e| source.report(e))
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
        let docs = paths.iter().map(load).collect::<Result<Vec<_>, _>>()?;
        let report = |(i, e): (usize, Diagnostic)| paths[i].report(e);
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
    if command == "syntax" {
        let errors = source::syntax(&file)?;
        if errors.is_empty() {
            return Ok(());
        }
        return Err(errors
            .iter()
            .map(|e| format!("{}:{e}", file.display()))
            .collect::<Vec<_>>()
            .join("\n"));
    }
    let source = Source::select(&file)?;
    let (main, mut models) = if command == "check" {
        source.load_models().map_err(|e| source.report(e))?
    } else {
        (load(&source)?, Vec::new())
    };
    if command == "export" {
        println!("{:#}", main.doc);
        return Ok(());
    }
    let deps = deps
        .iter()
        .map(|p| Source::select(p))
        .collect::<Result<Vec<_>, _>>()?;
    let mut docs = deps.iter().map(load).collect::<Result<Vec<_>, _>>()?;
    docs.push(main);
    let report = |(index, e)| deps.get(index).unwrap_or(&source).report(e);
    if !models.is_empty() {
        meanwhile_compiler::verification::compile(&docs, &mut models).map_err(report)?;
        if !summary {
            return Ok(());
        }
        // Summary and digest must describe only the normal exported document.
        let main = &mut docs[deps.len()];
        if let Some(views) = main.doc["views"].as_object_mut() {
            for property in models
                .iter()
                .flat_map(|model| &model.properties)
                .filter(|p| p.expect != mw::verify::Expectation::Empty)
            {
                views.remove(property.view.rsplit('.').next().unwrap());
            }
        }
    }
    let packs = compile_mw(&docs).map_err(report)?;
    if let Some(field) = field {
        let main = &docs[deps.len()];
        let output = inspect::render(main, &packs, &field, command == "diagram", &source.0)
            .map_err(|e| format!("{}: {e}", file.display()))?;
        println!("{output}");
    } else if summary {
        println!("{}", compiled_summary(&packs));
    }
    Ok(())
}

// Only explicit package_path requests in the private parse operation read files.
// Ordinary source buffers and the compile/calls side tables remain inert.
fn sdk(op: &str) -> Result<(), String> {
    let mut docs = Vec::new();
    let mut files = Vec::new();
    for (i, line) in io::stdin().lock().lines().enumerate() {
        let line = line.map_err(|e| e.to_string())?;
        let invalid = |message| {
            SourcePaths::error(
                i,
                Span {
                    file: 0,
                    start: 0,
                    end: 0,
                    line: 1,
                    col: 1,
                }
                .error(message),
                &[],
            )
        };
        let meta = SourcePaths::decode(&line).map_err(invalid)?;
        if let Some(path) = meta.package_path {
            if op != "parse" || !path.is_absolute() {
                return Err(invalid(
                    "package_path requires parse and an absolute path".to_owned(),
                ));
            }
            let source = Source::select(&path).map_err(invalid)?;
            docs.push(
                source
                    .load()
                    .map_err(|e| SourcePaths::error(i, e, &source.0))?,
            );
            files.push(source.0);
        } else {
            docs.push(
                Document::from_authoring_json(&line).map_err(|e| SourcePaths::error(i, e, &[]))?,
            );
            files.push(meta.source_files);
        }
    }
    let report = |(i, error): (usize, Diagnostic)| SourcePaths::error(i, error, &files[i]);
    match op {
        "parse" => {
            for (doc, paths) in docs.iter().zip(files) {
                println!("{}", SourcePaths::output(doc, &paths));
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
