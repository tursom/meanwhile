use super::{format, Files, Key, Source, Unit, Workspace, MANIFEST, MAX_FILE, TOO_LARGE};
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
const MW: &str = "blueprint.mw";
const YAML: &str = "blueprint.yaml";

#[derive(Default)]
pub(super) struct Folder {
    pub root: PathBuf,
    roots: Vec<PathBuf>,
    explicit: Vec<PathBuf>,
    previous: Files,
    current: OnceLock<Catalog>,
}

impl Folder {
    pub fn new(config: &Value) -> Option<Self> {
        let root = uri::to_path(config["uri"].as_str()?)?;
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
            ..Self::default()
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
                bytes: MAX_BYTES,
                catalog: Catalog::default(),
            };
            if let Err(error) = scan.discover() {
                // A partial index cannot establish uniqueness, even for a
                // candidate found before the limit was reached.
                scan.catalog.issue = Some(format!("incomplete package index: {error}"));
            }
            scan.catalog
        })
    }
}

#[derive(Default)]
pub(super) struct Catalog {
    pub files: Files,
    pub units: BTreeMap<PathBuf, Arc<Unit>>,
    pub issue: Option<String>,
    candidates: BTreeMap<Key, Vec<Arc<Unit>>>,
}

impl Catalog {
    pub fn packages(&self) -> Vec<Key> {
        if self.issue.is_some() {
            return vec![];
        }
        self.candidates
            .iter()
            .filter(|(_, units)| {
                units.len() == 1
                    && units[0].issue.is_none()
                    && units[0].sources().all(|s| s.text.is_ok())
            })
            .map(|(key, _)| key.clone())
            .collect()
    }

    pub fn lookup(&self, key: &Key) -> Result<Option<&Unit>, String> {
        let Some(units) = self.candidates.get(key) else {
            return Ok(None);
        };
        // A dual-source directory is a discovery error, not two packages.
        if units.len() > 1 {
            if let Some(issue) = units.iter().find_map(|u| u.issue.as_ref()) {
                return Err(issue.clone());
            }
        }
        match units.as_slice() {
            [one] => Ok(Some(one)),
            [a, b, ..] => Err(format!(
                "ambiguous package {}@{}: {} and {}",
                key.0, key.1, a.entry.uri, b.entry.uri
            )),
            _ => Ok(None),
        }
    }

    pub fn other_version(&self, id: &str) -> Option<u64> {
        self.candidates
            .keys()
            .find(|(name, _)| name == id)
            .map(|(_, v)| *v)
    }
}

// An open file may request a local package check without making that package
// importable. Only two-level resource directories and explicit paths do that.
#[derive(Default)]
struct Selection {
    tree: bool,
    paths: BTreeMap<PathBuf, bool>, // true for an explicit dependency
}

struct Scan<'a> {
    folder: &'a Folder,
    workspace: &'a Workspace,
    remaining: usize,
    bytes: usize,
    catalog: Catalog,
}

// The editor may open the workspace through a link. Keep its lexical URI and
// reject links below that boundary, including for overlays. Standalone files
// have an empty root, so every component is checked as before.
fn safe_directory(root: &Path, path: &Path) -> bool {
    let Ok(relative) = path.strip_prefix(root) else {
        return false;
    };
    let mut prefix = root.to_owned();
    for part in relative.components() {
        if part == Component::ParentDir {
            return false;
        }
        prefix.push(part);
        match fs::symlink_metadata(&prefix) {
            Ok(meta) if meta.is_dir() => (),
            // A new package may be open before its first save.
            Err(e) if e.kind() == io::ErrorKind::NotFound => return true,
            _ => return false,
        }
    }
    true
}

impl Scan<'_> {
    fn owns(&self, path: &Path) -> bool {
        self.workspace.owner(path).root == self.folder.root
    }

    fn entries(&mut self, dir: &Path, directories: bool) -> Result<BTreeSet<PathBuf>, String> {
        let mut result = BTreeSet::new();
        let entries = match fs::read_dir(dir) {
            Ok(entries) => entries,
            Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(result),
            Err(e) => return Err(format!("{}: {e}", dir.display())),
        };
        for entry in entries {
            self.remaining = self
                .remaining
                .checked_sub(1)
                .ok_or("directory entry limit exceeded")?;
            let entry = entry.map_err(|e| e.to_string())?;
            let path = entry.path();
            if !self.owns(&path) {
                continue;
            }
            if directories {
                if entry.file_type().map_err(|e| e.to_string())?.is_dir() {
                    result.insert(path);
                }
            } else if format(&path) == Some("mw") {
                if entry.file_name().to_str().is_none() {
                    return Err(format!("{}: non-UTF-8 member name", path.display()));
                }
                result.insert(path);
            }
        }
        Ok(result)
    }

    fn present(&self, path: &Path) -> bool {
        self.owns(path)
            && (self.workspace.buffers.contains_key(path)
                || !matches!(fs::symlink_metadata(path), Err(e) if e.kind() == io::ErrorKind::NotFound))
    }

    fn discover(&mut self) -> Result<(), String> {
        if self.folder.roots.len() > MAX_FILES || self.folder.explicit.len() > MAX_FILES {
            return Err("package configuration count limit exceeded".into());
        }
        let mut dirs = BTreeMap::<PathBuf, Selection>::new();
        let roots: BTreeSet<_> = self
            .folder
            .roots
            .iter()
            .filter(|p| self.owns(p) && safe_directory(&self.folder.root, p))
            .cloned()
            .collect();
        for root in &roots {
            for group in self.entries(root, true)? {
                for package in self.entries(&group, true)? {
                    dirs.entry(package).or_default().tree = true;
                }
            }
        }
        for path in &self.folder.explicit {
            if format(path).is_some() && self.owns(path) {
                if let Some(dir) = path.parent() {
                    dirs.entry(dir.to_owned())
                        .or_default()
                        .paths
                        .insert(path.clone(), true);
                }
            }
        }
        for path in self.workspace.buffers.keys() {
            if !self.owns(path) {
                continue;
            }
            if !path.is_absolute() {
                // Untitled buffers have no siblings or filesystem identity.
                let source = self.workspace.buffers[path].clone();
                self.catalog.files.insert(path.clone(), source.clone());
                self.catalog.units.insert(
                    path.clone(),
                    Arc::new(Unit {
                        entry: source,
                        members: vec![],
                        issue: None,
                    }),
                );
                continue;
            }
            let Some(dir) = path.parent() else { continue };
            let selection = dirs.entry(dir.to_owned()).or_default();
            selection.tree |= dir.ancestors().nth(2).is_some_and(|p| roots.contains(p));
            selection.paths.entry(path.clone()).or_insert(false);
        }
        for (dir, selection) in dirs {
            if !safe_directory(&self.folder.root, &dir) {
                for path in selection.paths.keys() {
                    if let Some(source) = self.workspace.buffers.get(path) {
                        self.catalog.units.insert(
                            path.clone(),
                            Arc::new(Unit {
                                entry: source.clone(),
                                members: vec![],
                                issue: Some(format!(
                                    "{}: invalid or linked package directory",
                                    dir.display()
                                )),
                            }),
                        );
                    }
                }
                continue;
            }
            self.directory(&dir, selection)?;
        }
        Ok(())
    }

    fn directory(&mut self, dir: &Path, selection: Selection) -> Result<(), String> {
        let manifest = dir.join(MANIFEST);
        let yaml = dir.join(YAML);
        let mw = dir.join(MW);
        let package_path = |p: &Path| p == manifest || p == yaml || format(p) == Some("mw");
        let inspect = selection.tree || selection.paths.keys().any(|p| package_path(p));
        let mut singles = selection
            .paths
            .iter()
            .filter(|(p, _)| self.present(p))
            .map(|(p, explicit)| (p.clone(), *explicit))
            .collect::<BTreeMap<_, _>>();
        let mut dual = false;
        if inspect && self.present(&manifest) {
            let mut members = self.entries(dir, false)?;
            let mut indexed = selection.tree;
            singles.retain(|path, explicit| {
                if !package_path(path) {
                    return true;
                }
                indexed |= *explicit;
                if format(path) == Some("mw") {
                    members.insert(path.clone());
                }
                false
            });
            let issue = if self.present(&yaml) {
                Some(format!(
                    "{}: cannot contain both pack.toml and blueprint.yaml",
                    dir.display()
                ))
            } else if members.is_empty() {
                Some(format!(
                    "{}: pack.toml requires at least one direct .mw member",
                    dir.display()
                ))
            } else {
                None
            };
            let mut members: Vec<_> = members.into_iter().collect();
            members.sort_by(|a, b| {
                a.file_name()
                    .and_then(|s| s.to_str())
                    .cmp(&b.file_name().and_then(|s| s.to_str()))
            });
            self.register(manifest, members, indexed, issue)?;
        } else if inspect {
            let has_mw = self.present(&mw);
            let has_yaml = self.present(&yaml);
            dual = has_mw && has_yaml;
            if selection.tree {
                if has_mw {
                    singles.insert(mw.clone(), true);
                }
                if has_yaml {
                    singles.insert(yaml.clone(), true);
                }
            }
        }
        for (path, indexed) in singles {
            let issue = (dual && (path == mw || path == yaml)).then(|| {
                format!(
                    "{}: cannot contain both blueprint.yaml and blueprint.mw",
                    dir.display()
                )
            });
            self.register(path, vec![], indexed, issue)?;
        }
        Ok(())
    }

    fn register(
        &mut self,
        path: PathBuf,
        members: Vec<PathBuf>,
        indexed: bool,
        issue: Option<String>,
    ) -> Result<(), String> {
        if self.catalog.files.len() + 1 + members.len() > MAX_FILES {
            return Err("package file count limit exceeded".into());
        }
        let entry = self.source(&path)?;
        let sources = members
            .iter()
            .map(|p| self.source(p))
            .collect::<Result<Vec<_>, _>>()?;
        let unit = Arc::new(Unit {
            entry,
            members: sources,
            issue,
        });
        if indexed {
            if let Some(header) = unit.entry.header() {
                self.catalog
                    .candidates
                    .entry(header.key.clone())
                    .or_default()
                    .push(unit.clone());
            }
        }
        for file in std::iter::once(path).chain(members) {
            self.catalog.units.insert(file, unit.clone());
        }
        Ok(())
    }

    fn source(&mut self, path: &Path) -> Result<Arc<Source>, String> {
        let open = self.workspace.buffers.get(path);
        let uri = open.map_or_else(|| uri::from_path(path), |s| s.uri.clone());
        let valid = match fs::symlink_metadata(path) {
            Ok(meta) => meta.is_file(),
            Err(e) => open.is_some() && e.kind() == io::ErrorKind::NotFound,
        };
        let source = if !valid {
            Arc::new(Source::new(
                path,
                uri,
                Err("expected an ordinary file, not a link or directory"),
            ))
        } else if let Some(open) = open {
            let text = open.text.as_deref().map_err(|e| format!("{uri}: {e}"))?;
            self.bytes = self
                .bytes
                .checked_sub(text.len())
                .ok_or("total source byte limit exceeded")?;
            Arc::clone(open)
        } else {
            // Compare bytes, not timestamps: equal-length edits can share a tick.
            let mut bytes = Vec::new();
            fs::File::open(path)
                .and_then(|file| {
                    file.take((self.bytes.min(MAX_FILE) + 1) as u64)
                        .read_to_end(&mut bytes)
                })
                .map_err(|e| format!("{}: {e}", path.display()))?;
            if bytes.len() > MAX_FILE {
                return Err(format!("{uri}: {TOO_LARGE}"));
            }
            self.bytes = self
                .bytes
                .checked_sub(bytes.len())
                .ok_or("total source byte limit exceeded")?;
            let text = String::from_utf8(bytes).map_err(|_| "source is not valid UTF-8");
            self.folder
                .previous
                .get(path)
                .filter(|s| s.uri == uri && s.text == text)
                .cloned()
                .unwrap_or_else(|| Arc::new(Source::new(path, uri, text)))
        };
        if source.format == "mw"
            && source
                .text
                .as_ref()
                .is_ok_and(|text| text.len() > (1 << 20) && text.chars().count() > (1 << 20))
        {
            return Err(format!("{}: source exceeds 1 Mi characters", source.uri));
        }
        self.catalog.files.insert(path.to_owned(), source.clone());
        Ok(source)
    }
}
