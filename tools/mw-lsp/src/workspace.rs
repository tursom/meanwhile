//! A refresh starts a new snapshot. Resolve each folder on first use, never
//! while receiving edits to another folder. An entry and its direct members
//! share one compilation unit, but never a source coordinate system.
mod catalog;
mod closure;
mod header;
#[cfg(test)]
mod tests;

use crate::{analysis, uri};
use catalog::{Catalog, Folder};
use header::Header;
use meanwhile_blueprint::{mw, package};
use serde_json::Value;
use std::collections::BTreeMap;
use std::path::{Path, PathBuf};
use std::sync::{Arc, OnceLock};

type Key = (String, u64);
type Problem = (String, usize, usize, String);
type Files = BTreeMap<PathBuf, Arc<Source>>;

const MAX_FILE: usize = 4 << 20; // up to 1 Mi Unicode scalars in MW
const TOO_LARGE: &str = "source exceeds workspace file size limit";
const MANIFEST: &str = "pack.toml";

struct Source {
    uri: String,
    name: String,
    format: &'static str,
    text: Result<String, &'static str>,
    manifest: Option<Result<package::Header, mw::Diagnostic>>,
    header: OnceLock<Option<Header>>,
}

impl Source {
    fn new(path: &Path, uri: String, text: Result<String, &'static str>) -> Self {
        let format = format(path).unwrap_or("mw");
        let manifest = text
            .as_deref()
            .ok()
            .filter(|_| format == "toml")
            .map(package::parse_header);
        Self {
            uri,
            name: path
                .file_name()
                .unwrap_or_default()
                .to_string_lossy()
                .into_owned(),
            format,
            text,
            manifest,
            header: OnceLock::new(),
        }
    }

    fn header(&self) -> Option<&Header> {
        self.header
            .get_or_init(|| {
                if let Some(result) = &self.manifest {
                    let h = result.as_ref().ok()?;
                    return Some(Header {
                        key: (h.name.clone(), h.version.into()),
                        imports: h
                            .dependencies
                            .iter()
                            .map(|(name, version, span)| ((name.clone(), (*version).into()), *span))
                            .collect(),
                    });
                }
                Header::read(self.text.as_ref().ok()?, self.format)
            })
            .as_ref()
    }
}

struct Unit {
    entry: Arc<Source>,
    // In the exact order passed to parse_package: Span.file starts at 1.
    members: Vec<Arc<Source>>,
    issue: Option<String>,
}

impl Unit {
    fn source(&self, file: usize) -> &Source {
        file.checked_sub(1)
            .and_then(|i| self.members.get(i))
            .unwrap_or(&self.entry)
    }

    fn sources(&self) -> impl Iterator<Item = &Source> {
        std::iter::once(self.entry.as_ref()).chain(self.members.iter().map(Arc::as_ref))
    }
}

fn format(path: &Path) -> Option<&'static str> {
    if path.ends_with(MANIFEST) {
        return Some("toml");
    }
    if path.file_name()?.as_encoded_bytes().ends_with(b".mw") {
        return Some("mw");
    }
    match path.extension()?.to_str()? {
        "yaml" | "yml" => Some("yaml"),
        "json" => Some("json"),
        _ => None,
    }
}

// Use lexical paths, never canonicalize a symlink into another source's overlay.
// Non-file buffers have private, relative keys and never participate in discovery.
fn buffer_path(uri: &str) -> PathBuf {
    uri::to_path(uri).unwrap_or_else(|| PathBuf::from(format!("buffer:{uri}")))
}

#[derive(Default)]
pub struct Workspace {
    folders: Vec<Folder>,
    buffers: Files,
    standalone: Folder,
}

impl Workspace {
    pub fn new(folders: &Value) -> Self {
        let mut folders: Vec<_> = folders
            .as_array()
            .into_iter()
            .flatten()
            .filter_map(Folder::new)
            .collect();
        folders.sort_by_key(|f| std::cmp::Reverse(f.root.components().count()));
        Self {
            folders,
            ..Self::default()
        }
    }

    pub fn refresh(&mut self, buffers: &BTreeMap<String, String>) {
        for folder in self.folders.iter_mut().chain([&mut self.standalone]) {
            folder.invalidate();
        }
        let mut old = std::mem::take(&mut self.buffers);
        for (uri, text) in buffers {
            let path = buffer_path(uri);
            let source = old
                .remove(&path)
                .filter(|s| s.uri == *uri && s.text.as_ref() == Ok(text))
                .unwrap_or_else(|| {
                    let text = (text.len() <= MAX_FILE)
                        .then(|| text.clone())
                        .ok_or(TOO_LARGE);
                    Arc::new(Source::new(&path, uri.clone(), text))
                });
            self.buffers.insert(path, source);
        }
    }

    fn owner(&self, path: &Path) -> &Folder {
        self.folders
            .iter()
            .find(|f| path.starts_with(&f.root))
            .unwrap_or(&self.standalone)
    }

    fn catalog(&self, path: &Path) -> &Catalog {
        self.owner(path).catalog(self)
    }

    fn input(&self, uri: &str) -> Option<(&Unit, &Catalog)> {
        let path = buffer_path(uri);
        let catalog = self.catalog(&path);
        Some((catalog.units.get(&path)?, catalog))
    }

    pub fn entry<'a>(&'a self, uri: &'a str) -> &'a str {
        self.input(uri).map_or(uri, |(unit, _)| &unit.entry.uri)
    }

    pub fn text(&self, uri: &str) -> Option<&str> {
        let path = buffer_path(uri);
        self.catalog(&path).files.get(&path)?.text.as_deref().ok()
    }

    pub fn visible(&self, uri: &str) -> Vec<(&str, &str)> {
        let Some((unit, catalog)) = self.input(uri) else {
            return vec![];
        };
        closure::visible(unit, catalog)
            .into_iter()
            .flat_map(Unit::sources)
            .filter_map(|s| Some((s.uri.as_str(), s.text.as_deref().ok()?)))
            .collect()
    }

    pub fn analysis_files(&self, uri: &str) -> Vec<analysis::File<'_>> {
        let Some((unit, catalog)) = self.input(uri) else {
            return vec![];
        };
        let mut files = Vec::new();
        for (group, unit) in closure::visible(unit, catalog).into_iter().enumerate() {
            let manifest = unit.entry.manifest.as_ref().and_then(|h| h.as_ref().ok());
            for (file, s) in unit.sources().enumerate() {
                if let Ok(text) = &s.text {
                    let kind = match (file, s.format) {
                        (0, "toml") => analysis::Kind::Manifest(manifest),
                        (0, _) => analysis::Kind::Standalone,
                        (n, _) => analysis::Kind::Member(n),
                    };
                    files.push(analysis::File {
                        uri: &s.uri,
                        text,
                        group,
                        kind,
                    });
                }
            }
        }
        if let Some(at) = files.iter().position(|s| s.group == 0 && s.uri == uri) {
            files[..=at].rotate_right(1);
            files
        } else {
            vec![]
        }
    }

    pub fn packages(&self, uri: &str) -> Vec<Key> {
        self.catalog(&buffer_path(uri)).packages()
    }

    pub fn check(&self, uri: &str) -> Vec<Problem> {
        let path = buffer_path(uri);
        let catalog = self.catalog(&path);
        let Some(unit) = catalog.units.get(&path) else {
            let issue = catalog
                .issue
                .as_deref()
                .unwrap_or("source not in workspace snapshot");
            return vec![(uri.into(), 0, 0, issue.into())];
        };
        closure::check(unit, catalog)
    }
}
