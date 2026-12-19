use super::{Catalog, Header, Key, Problem, Unit};
use meanwhile_blueprint::mw::{self, Diagnostic, Document, Span};
use meanwhile_compiler::compile_mw;
use std::collections::BTreeMap;

const MAX_DEPTH: usize = 64;
const MAX_IMPORTS: usize = 8192;
const FILE: Span = Span {
    file: 0,
    start: 0,
    end: 0,
    line: 1,
    col: 1,
};

#[derive(Clone, Copy)]
struct Input<'a> {
    unit: &'a Unit,
    // The first edge of the path from the current document, including for
    // errors several levels down. A diamond uses the first path in source order.
    via: Option<Span>,
}

struct Closure<'a> {
    root: &'a Unit,
    catalog: &'a Catalog,
    active: Vec<Key>,
    versions: BTreeMap<String, u64>,
    remaining: usize,
    // Editing consumers need the current package first. Compiler indices
    // refer to the postorder inputs instead, with the current package last.
    visible: Vec<&'a Unit>,
    inputs: Vec<Input<'a>>,
    docs: Vec<Document>,
}

impl<'a> Closure<'a> {
    fn new(root: &'a Unit, catalog: &'a Catalog) -> Self {
        Self {
            root,
            catalog,
            active: vec![],
            versions: BTreeMap::new(),
            remaining: MAX_IMPORTS,
            visible: vec![],
            inputs: vec![],
            docs: vec![],
        }
    }

    fn report(&self, input: Input, error: Diagnostic) -> Vec<Problem> {
        let span = error.span;
        let uri = &input.unit.source(span.file).uri;
        let message = if span == FILE {
            format!("{} (file-level diagnostic)", error.message)
        } else {
            error.message
        };
        let mut errors = vec![(uri.clone(), span.start, span.end, message)];
        if let Some(via) = input.via {
            errors.push((
                self.root.source(via.file).uri.clone(),
                via.start,
                via.end,
                format!("dependency {uri}: {}", errors[0].3),
            ));
        }
        errors
    }

    fn document(&self, input: Input) -> Result<Document, Vec<Problem>> {
        let unit = input.unit;
        let source = &unit.entry;
        let text = source
            .text
            .as_deref()
            .map_err(|e| self.report(input, FILE.error(*e)))?;
        let result = if let Some(manifest) = &source.manifest {
            let header = manifest
                .as_ref()
                .map_err(|e| self.report(input, e.span.error(&e.message)))?;
            let mut files = Vec::with_capacity(unit.members.len());
            for (i, member) in unit.members.iter().enumerate() {
                let span = Span {
                    file: i + 1,
                    ..FILE
                };
                let body = member
                    .text
                    .as_deref()
                    .map_err(|e| self.report(input, span.error(*e)))?;
                files.push((member.name.as_str(), body));
            }
            mw::parse_package(header, &files)
        } else {
            Document::from_source(text, source.format)
        };
        result.map_err(|error| {
            // Only recover after strict parsing fails. Never compile a partial
            // tree. Isolated member recovery numbers each input as file 1.
            let mut issues = Vec::new();
            if input.via.is_none() {
                for (file, source) in unit.sources().enumerate() {
                    if source.format != "mw" {
                        continue;
                    }
                    let Ok(text) = &source.text else { continue };
                    let diagnostics = if file == 0 {
                        mw::syntax_diagnostics(text)
                    } else {
                        mw::syntax_member(text)
                    };
                    for mut diagnostic in diagnostics {
                        diagnostic.span.file = file;
                        issues.extend(self.report(input, diagnostic));
                    }
                }
            }
            if issues.is_empty() {
                self.report(input, error)
            } else {
                issues
            }
        })
    }

    fn visit(&mut self, input: Input<'a>, strict: bool) -> Result<(), Vec<Problem>> {
        let source = &input.unit.entry;
        self.visible.push(input.unit);
        if let Some(issue) = self
            .catalog
            .issue
            .as_deref()
            .or(input.unit.issue.as_deref())
        {
            return Err(self.report(input, FILE.error(issue)));
        }
        let doc = strict.then(|| self.document(input)).transpose()?;
        // For a strict walk only the actual Document decides which edges to
        // follow. A malformed YAML/JSON schema is diagnosed by compile_mw.
        let parsed = doc.as_ref().and_then(Header::from_document);
        let header = if strict {
            parsed.as_ref()
        } else {
            source.header()
        };
        if let Some(header) = header {
            if input.via.is_none() {
                if let Err(error) = self.catalog.lookup(&header.key) {
                    return Err(self.report(input, FILE.error(error)));
                }
            }
            self.versions.insert(header.key.0.clone(), header.key.1);
            self.active.push(header.key.clone());
            for (key, span) in &header.imports {
                self.follow(input, key, *span, strict)?;
            }
            self.active.pop();
        }
        if let Some(doc) = doc {
            self.inputs.push(input);
            self.docs.push(doc);
        }
        Ok(())
    }

    fn follow(
        &mut self,
        input: Input<'a>,
        key: &Key,
        span: Span,
        strict: bool,
    ) -> Result<(), Vec<Problem>> {
        if self.remaining == 0 || self.active.len() >= MAX_DEPTH {
            return Err(self.report(input, span.error("dependency traversal limit exceeded")));
        }
        self.remaining -= 1;
        let fail = |reason: &str| {
            let chain = self
                .active
                .iter()
                .chain([key])
                .map(|(id, v)| format!("{id}@{v}"))
                .collect::<Vec<_>>()
                .join(" -> ");
            self.report(input, span.error(format!("{reason}: {chain}")))
        };
        if let Some(version) = self.versions.get(&key.0) {
            if *version != key.1 {
                return Err(fail(&format!("version conflict with {}@{version}", key.0)));
            }
            if strict && self.active.contains(key) {
                return Err(fail("cyclic dependency"));
            }
            return Ok(());
        }
        let unit = match self.catalog.lookup(key) {
            Ok(Some(unit)) => unit,
            // An unresolved import must not hide a different, well-formed
            // import during completion. Never pick an ambiguous candidate.
            _ if !strict => return Ok(()),
            Ok(None) => {
                if let Some(version) = self.catalog.other_version(&key.0) {
                    return Err(fail(&format!(
                        "dependency version mismatch (found {}@{version})",
                        key.0
                    )));
                }
                return Err(fail("missing dependency (configure meanwhile.packRoots or meanwhile.dependencyFiles)"));
            }
            Err(error) => return Err(fail(&error)),
        };
        self.visit(
            Input {
                unit,
                via: input.via.or(Some(span)),
            },
            strict,
        )
    }
}

pub(super) fn visible<'a>(root: &'a Unit, catalog: &'a Catalog) -> Vec<&'a Unit> {
    let mut closure = Closure::new(root, catalog);
    if closure
        .visit(
            Input {
                unit: root,
                via: None,
            },
            false,
        )
        .is_err()
    {
        // Incompatible versions or an incomplete catalog cannot
        // establish a unique cross-file binding.
        closure.visible.truncate(1);
    }
    closure.visible
}

pub(super) fn check(root: &Unit, catalog: &Catalog) -> Vec<Problem> {
    let mut closure = Closure::new(root, catalog);
    if let Err(errors) = closure.visit(
        Input {
            unit: root,
            via: None,
        },
        true,
    ) {
        return errors;
    }
    match compile_mw(&closure.docs) {
        Ok(_) => vec![],
        Err((index, error)) => closure.report(closure.inputs[index], error),
    }
}
