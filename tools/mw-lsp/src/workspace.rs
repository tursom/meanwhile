//! A refresh starts a new snapshot. Resolve each folder on first use, never
//! while receiving edits to another folder. No directory is a compilation unit.
mod catalog;
mod closure;
mod header;
#[cfg(test)]
mod tests;

use crate::uri;
use catalog::{Catalog, Folder};
use header::Header;
use serde_json::Value;
use std::collections::BTreeMap;
use std::path::{Path, PathBuf};
use std::sync::{Arc, OnceLock};

type Key = (String, u64);
type Problem = (String, usize, usize, String);
type Files = BTreeMap<PathBuf, Arc<Source>>;

const MAX_FILE: usize = 4 << 20; // up to 1 Mi Unicode scalars in MW
const TOO_LARGE: &str = "source exceeds workspace file size limit";

struct Source {
    uri: String,
    format: &'static str,
    text: Result<String, &'static str>,
    header: OnceLock<Option<Header>>,
}

impl Source {
    fn new(path: &Path, uri: String, text: Result<String, &'static str>) -> Self {
        Self {
            uri,
            format: format(path).unwrap_or("mw"),
            text,
            header: OnceLock::new(),
        }
    }

    fn header(&self) -> Option<&Header> {
        self.header
            .get_or_init(|| Header::read(self.text.as_ref().ok()?, self.format))
            .as_ref()
    }
}

fn format(path: &Path) -> Option<&'static str> {
    match path.extension()?.to_str()? {
        "mw" => Some("mw"),
        "yaml" | "yml" => Some("yaml"),
        "json" => Some("json"),
        _ => None,
    }
}

// Non-file buffers have a private, relative key and never participate in discovery.
fn buffer_path(uri: &str) -> PathBuf {
    uri::to_path(uri)
        .map(|p| catalog::canonical(&p).unwrap_or(p))
        .unwrap_or_else(|| PathBuf::from(format!("buffer:{uri}")))
}

#[derive(Default)]
pub struct Workspace {
    folders: Vec<Folder>,
    buffers: Files,
    // Keep an open URI bound to the same file for the entire snapshot, even
    // if its link is retargeted while a check is running.
    paths: BTreeMap<String, PathBuf>,
    standalone: Catalog,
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
        for folder in &mut self.folders {
            folder.invalidate();
        }
        let mut old = std::mem::take(&mut self.buffers);
        self.paths.clear();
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
            self.paths.insert(uri.clone(), path.clone());
            self.buffers.insert(path, source);
        }
    }

    fn owner(&self, path: &Path) -> Option<&Folder> {
        self.folders.iter().find(|f| path.starts_with(&f.root))
    }

    fn catalog(&self, path: &Path) -> &Catalog {
        self.owner(path)
            .map_or(&self.standalone, |f| f.catalog(self))
    }

    fn path(&self, uri: &str) -> PathBuf {
        self.paths
            .get(uri)
            .cloned()
            .unwrap_or_else(|| buffer_path(uri))
    }

    fn input(&self, uri: &str) -> Option<(&Source, &Catalog)> {
        let path = self.path(uri);
        let catalog = self.catalog(&path);
        let source = self
            .buffers
            .get(&path)
            .or_else(|| catalog.files.get(&path))?;
        Some((source, catalog))
    }

    pub fn visible(&self, uri: &str) -> Vec<(&str, &str)> {
        let Some((source, catalog)) = self.input(uri) else {
            return vec![];
        };
        closure::visible(source, catalog)
    }

    pub fn packages(&self, uri: &str) -> Vec<(String, u64)> {
        self.catalog(&self.path(uri)).packages()
    }

    pub fn check(&self, uri: &str) -> Vec<(String, usize, usize, String)> {
        let Some((source, catalog)) = self.input(uri) else {
            return vec![(uri.into(), 0, 0, "source not in workspace snapshot".into())];
        };
        closure::check(source, catalog)
    }
}
