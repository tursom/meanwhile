use super::{format, Files, Key, Source, Workspace, MAX_FILE, TOO_LARGE};
use crate::uri;
use serde_json::Value;
use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::io::{self, Read};
use std::path::{Component, Path, PathBuf};
use std::sync::{Arc, OnceLock};

const MAX_ENTRIES: usize = 8192;
const MAX_FILES: usize = 1024;
const MAX_BYTES: usize = 16 << 20;
const NAMES: [&str; 2] = ["blueprint.mw", "blueprint.yaml"];

// Unsaved files may not even have a parent directory yet. Resolve the
// longest existing ancestor, but never treat a dangling link as a new file.
pub(super) fn canonical(path: &Path) -> Option<PathBuf> {
    let mut ancestor = path;
    loop {
        match ancestor.canonicalize() {
            Ok(base) if path == ancestor => return Some(base),
            Ok(base) => return Some(base.join(path.strip_prefix(ancestor).ok()?)),
            Err(e) if e.kind() == io::ErrorKind::NotFound => {
                if ancestor.symlink_metadata().is_ok() {
                    return None;
                }
                ancestor = ancestor.parent()?;
            }
            Err(_) => return None,
        }
    }
}

pub(super) struct Folder {
    pub root: PathBuf,
    roots: Vec<PathBuf>,
    explicit: Vec<PathBuf>,
    previous: Files,
    current: OnceLock<Catalog>,
}

impl Folder {
    pub fn new(config: &Value) -> Option<Self> {
        let root = canonical(&uri::to_path(config["uri"].as_str()?)?)?;
        let paths = |key: &str| -> Vec<PathBuf> {
            config[key]
                .as_array()
                .into_iter()
                .flatten()
                .filter_map(Value::as_str)
                .filter_map(|name| {
                    if let Some(path) = uri::to_path(name) {
                        return path.starts_with(&root).then_some(path);
                    }
                    let path = Path::new(name);
                    let relative = path
                        .components()
                        .all(|c| matches!(c, Component::Normal(_) | Component::CurDir));
                    (relative && !name.is_empty() && !name.contains([':', '\\', '\0']))
                        .then(|| root.join(path))
                })
                .take(MAX_FILES + 1)
                .collect()
        };
        let mut roots = paths("packRoots");
        if config["packRoots"].as_array().is_none_or(Vec::is_empty) {
            roots.push(root.join("packs"));
        }
        Some(Self {
            roots,
            explicit: paths("dependencyFiles"),
            root,
            previous: Files::new(),
            current: OnceLock::new(),
        })
    }

    pub fn invalidate(&mut self) {
        if let Some(catalog) = self.current.take() {
            self.previous = catalog.files;
        }
    }

    pub fn catalog(&self, workspace: &Workspace) -> &Catalog {
        self.current.get_or_init(|| {
            let mut scan = Scan {
                folder: self,
                workspace,
                remaining: MAX_ENTRIES,
                paths: BTreeMap::new(),
            };
            let mut catalog = Catalog::default();
            if let Err(error) = scan.discover().and_then(|_| scan.load(&mut catalog)) {
                // A partial index cannot establish uniqueness, even for a
                // candidate found before the limit was reached.
                catalog.issue = Some(format!("incomplete package index: {error}"));
            }
            catalog
        })
    }
}

#[derive(Default)]
pub(super) struct Catalog {
    pub files: Files,
    pub issue: Option<String>,
    candidates: BTreeMap<Key, Vec<Arc<Source>>>,
    conflicts: BTreeMap<String, String>,
}

impl Catalog {
    pub fn packages(&self) -> Vec<Key> {
        if self.issue.is_some() {
            return vec![];
        }
        self.candidates
            .iter()
            .filter(|(_, sources)| {
                sources.len() == 1 && !self.conflicts.contains_key(&sources[0].uri)
            })
            .map(|(key, _)| key.clone())
            .collect()
    }

    pub fn conflict(&self, source: &Source) -> Option<&str> {
        self.conflicts.get(&source.uri).map(String::as_str)
    }

    pub fn lookup(&self, key: &Key) -> Result<Option<&Source>, String> {
        let Some(sources) = self.candidates.get(key) else {
            return Ok(None);
        };
        // mwc diagnoses a dual-source directory before resolving package IDs.
        if let Some(issue) = sources.iter().find_map(|s| self.conflict(s)) {
            return Err(issue.into());
        }
        match sources.as_slice() {
            [one] => Ok(Some(one)),
            [a, b, ..] => Err(format!(
                "ambiguous package {}@{}: {} and {}",
                key.0, key.1, a.uri, b.uri
            )),
            _ => Ok(None),
        }
    }
}

struct Scan<'a> {
    folder: &'a Folder,
    workspace: &'a Workspace,
    remaining: usize,
    // Check dual-source conflicts by directory entry, deduplicate reads by
    // physical path. A local link to the other source is still a conflict.
    paths: BTreeMap<PathBuf, PathBuf>,
}

impl Scan<'_> {
    // Check ownership after resolving links and before opening any directory
    // or source. A nested workspace is not part of its parent's catalog.
    fn owned(&self, path: &Path) -> Option<PathBuf> {
        let path = canonical(path)?;
        (self.workspace.owner(&path)?.root == self.folder.root).then_some(path)
    }

    fn directories(&mut self, dir: &Path) -> Result<BTreeSet<PathBuf>, String> {
        let mut dirs = BTreeSet::new();
        let entries = fs::read_dir(dir).map_err(|e| format!("{}: {e}", dir.display()))?;
        for entry in entries {
            self.remaining = self
                .remaining
                .checked_sub(1)
                .ok_or("directory entry limit exceeded")?;
            let path = entry.map_err(|e| e.to_string())?.path();
            if let Some(path) = self.owned(&path).filter(|p| p.is_dir()) {
                dirs.insert(path);
            }
        }
        Ok(dirs)
    }

    fn candidate(&mut self, entry: &Path) -> Result<(), String> {
        if let Some(path) = self.owned(entry) {
            if format(&path).is_some()
                && (self.workspace.buffers.contains_key(&path) || path.is_file())
            {
                self.paths.insert(entry.to_owned(), path);
                if self.paths.len() > MAX_FILES {
                    return Err("package file count limit exceeded".into());
                }
            }
        }
        Ok(())
    }

    fn discover(&mut self) -> Result<(), String> {
        if self.folder.roots.len() > MAX_FILES || self.folder.explicit.len() > MAX_FILES {
            return Err("package configuration count limit exceeded".into());
        }
        for path in &self.folder.explicit {
            if format(path).is_some() {
                self.candidate(path)?;
            }
        }
        let roots: BTreeSet<_> = self
            .folder
            .roots
            .iter()
            .filter_map(|p| self.owned(p))
            .collect();
        for root in &roots {
            if root.is_dir() {
                for group in self.directories(root)? {
                    for package in self.directories(&group)? {
                        for name in NAMES {
                            self.candidate(&package.join(name))?;
                        }
                    }
                }
            }
        }
        // Include newly created buffers, even under not-yet-created groups.
        for path in self.workspace.buffers.keys() {
            if path.ancestors().nth(3).is_some_and(|p| roots.contains(p))
                && NAMES.iter().any(|name| path.ends_with(name))
            {
                self.candidate(path)?;
            }
        }
        Ok(())
    }

    fn source(&self, path: &Path, remaining: &mut usize) -> Result<Arc<Source>, String> {
        if let Some(open) = self.workspace.buffers.get(path) {
            let text = open
                .text
                .as_deref()
                .map_err(|e| format!("{}: {e}", open.uri))?;
            *remaining = remaining
                .checked_sub(text.len())
                .ok_or("total source byte limit exceeded")?;
            return Ok(Arc::clone(open));
        }
        // Compare bytes, not timestamps: saves can replace a file with one
        // of the same length within the filesystem's clock tick.
        let mut bytes = Vec::new();
        fs::File::open(path)
            .and_then(|file| {
                file.take(((*remaining).min(MAX_FILE) + 1) as u64)
                    .read_to_end(&mut bytes)
            })
            .map_err(|e| format!("{}: {e}", path.display()))?;
        let uri = uri::from_path(path);
        if bytes.len() > MAX_FILE {
            return Err(format!("{uri}: {TOO_LARGE}"));
        }
        *remaining = remaining
            .checked_sub(bytes.len())
            .ok_or("total source byte limit exceeded")?;
        // An invalid document consumes budget but has no declared identity.
        // Like malformed JSON, it must not poison unrelated checks.
        let text = String::from_utf8(bytes).map_err(|_| "source is not valid UTF-8");
        Ok(self
            .folder
            .previous
            .get(path)
            .filter(|s| s.uri == uri && s.text == text)
            .cloned()
            .unwrap_or_else(|| Arc::new(Source::new(path, uri, text))))
    }

    fn load(&self, catalog: &mut Catalog) -> Result<(), String> {
        let mut remaining = MAX_BYTES;
        for (entry, path) in &self.paths {
            let dual = NAMES.iter().any(|name| entry.ends_with(name))
                && NAMES
                    .iter()
                    .all(|name| self.paths.contains_key(&entry.with_file_name(name)));
            if dual {
                let uri = self
                    .workspace
                    .buffers
                    .get(path)
                    .map_or_else(|| uri::from_path(path), |s| s.uri.clone());
                catalog.conflicts.insert(
                    uri,
                    format!(
                        "{}: cannot contain both blueprint.yaml and blueprint.mw",
                        entry.parent().unwrap().display()
                    ),
                );
            }
            if catalog.files.contains_key(path) {
                continue;
            }
            let source = self.source(path, &mut remaining)?;
            if source.format == "mw"
                && source
                    .text
                    .as_ref()
                    .is_ok_and(|text| text.len() > (1 << 20) && text.chars().count() > (1 << 20))
            {
                return Err(format!("{}: source exceeds 1 Mi characters", source.uri));
            }
            if let Some(header) = source.header() {
                catalog
                    .candidates
                    .entry(header.key.clone())
                    .or_default()
                    .push(Arc::clone(&source));
            }
            catalog.files.insert(path.clone(), source);
        }
        Ok(())
    }
}
