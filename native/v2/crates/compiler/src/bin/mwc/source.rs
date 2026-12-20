//! Path resolution belongs to the authoring tool, not to the MW parser.
use meanwhile_blueprint::{
    mw::{self, Diagnostic, Document, Span},
    package,
};
use std::{
    fs,
    io::{self, Read},
    path::{Path, PathBuf},
};

const MANIFEST: &str = "pack.toml";

fn read(path: &Path) -> io::Result<String> {
    if path == Path::new("-") {
        let mut source = String::new();
        io::stdin().read_to_string(&mut source).map(|_| source)
    } else {
        fs::read_to_string(path)
    }
}

fn here(path: &Path, e: impl std::fmt::Display) -> String {
    format!("{}: {e}", path.display())
}

fn kind(path: &Path) -> Result<Option<fs::FileType>, String> {
    match fs::symlink_metadata(path) {
        Ok(m) if m.is_symlink() => Err(here(path, "symbolic links are not package sources")),
        Ok(m) => Ok(Some(m.file_type())),
        Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(None),
        Err(e) => Err(here(path, e)),
    }
}

fn file(path: &Path) -> Result<bool, String> {
    match kind(path)? {
        Some(t) if !t.is_file() => Err(here(path, "expected a regular file")),
        other => Ok(other.is_some()),
    }
}

fn entries(dir: &Path) -> Result<Vec<PathBuf>, String> {
    if !kind(dir)?.is_some_and(|t| t.is_dir()) {
        return Err(here(dir, "expected a directory"));
    }
    let mut paths = fs::read_dir(dir)
        .and_then(|it| {
            it.map(|entry| entry.map(|e| e.path()))
                .collect::<io::Result<Vec<_>>>()
        })
        .map_err(|e| here(dir, e))?;
    // Sort by Unicode filename (Rust str order is UTF-8 byte order), even on Windows.
    paths.sort_by(|a, b| {
        a.file_name()
            .and_then(|s| s.to_str())
            .cmp(&b.file_name().and_then(|s| s.to_str()))
    });
    Ok(paths)
}

fn directories(root: &Path) -> Result<Vec<PathBuf>, String> {
    let mut dirs = Vec::new();
    for path in entries(root)? {
        if kind(&path)?.is_some_and(|t| t.is_dir()) {
            dirs.push(path);
        }
    }
    Ok(dirs)
}

fn parent(path: &Path) -> &Path {
    path.parent()
        .filter(|p| !p.as_os_str().is_empty())
        .unwrap_or(Path::new("."))
}

fn member(path: &Path) -> bool {
    path.file_name()
        .is_some_and(|s| s.as_encoded_bytes().ends_with(b".mw"))
}

/// A broken sibling must not prevent syntax checking this buffer. Only the
/// existence of the manifest matters, not its validity or the member list.
pub fn syntax(path: &Path) -> Result<Vec<Diagnostic>, String> {
    if path != Path::new("-") && !file(path)? {
        return Err(here(path, "file not found"));
    }
    let text = read(path).map_err(|e| here(path, e))?;
    Ok(if path.ends_with(MANIFEST) {
        package::parse_header(&text).err().into_iter().collect()
    } else if member(path) && file(&parent(path).join(MANIFEST))? {
        mw::syntax_member(&text)
    } else {
        mw::syntax_diagnostics(&text)
    })
}

/// Paths indexed by Span.file. Slot zero is either a standalone file or pack.toml.
pub struct Source(pub Vec<PathBuf>);

impl Source {
    fn directory(dir: &Path) -> Result<Option<Self>, String> {
        let manifest = dir.join(MANIFEST);
        let yaml = dir.join("blueprint.yaml");
        let mw = dir.join("blueprint.mw");
        if file(&manifest)? {
            if file(&yaml)? {
                return Err(here(
                    dir,
                    "cannot contain both blueprint.yaml and pack.toml",
                ));
            }
            let mut paths = vec![manifest];
            for path in entries(dir)? {
                if !member(&path) {
                    continue;
                }
                if path.to_str().is_none() || !file(&path)? {
                    return Err(here(&path, "expected a regular UTF-8 named source"));
                }
                paths.push(path);
            }
            if paths.len() == 1 {
                return Err(here(dir, "pack.toml requires at least one .mw member"));
            }
            return Ok(Some(Self(paths)));
        }
        match (file(&mw)?, file(&yaml)?) {
            (true, true) => Err(here(
                dir,
                "cannot contain both blueprint.yaml and blueprint.mw",
            )),
            (true, false) => Ok(Some(Self(vec![mw]))),
            (false, true) => Ok(Some(Self(vec![yaml]))),
            _ => Ok(None),
        }
    }

    pub fn select(path: &Path) -> Result<Self, String> {
        if path == Path::new("-") {
            return Ok(Self(vec![path.to_owned()]));
        }
        if kind(path)?.is_some_and(|t| t.is_dir()) {
            return Self::directory(path)?.ok_or_else(|| here(path, "no package found"));
        }
        if !file(path)? {
            return Err(here(path, "file not found"));
        }
        let dir = parent(path);
        if path.ends_with(MANIFEST)
            || path.ends_with("blueprint.mw")
            || path.ends_with("blueprint.yaml")
            || (member(path) && file(&dir.join(MANIFEST))?)
        {
            let source = Self::directory(dir)?.ok_or_else(|| here(dir, "no package found"))?;
            if !source.0.iter().any(|p| p.file_name() == path.file_name()) {
                return Err(here(path, "not a member of this package"));
            }
            return Ok(source);
        }
        Ok(Self(vec![path.to_owned()]))
    }

    pub fn load(&self) -> Result<Document, Diagnostic> {
        self.load_inner(false).map(|(doc, _)| doc)
    }

    /// Private projections are only for `verify` and the throwaway check pass.
    pub fn load_models(&self) -> Result<(Document, Vec<mw::verify::Model>), Diagnostic> {
        self.load_inner(true)
    }

    fn load_inner(&self, models: bool) -> Result<(Document, Vec<mw::verify::Model>), Diagnostic> {
        let input = |file: usize| {
            read(&self.0[file]).map_err(|message| {
                Span {
                    file,
                    start: 0,
                    end: 0,
                    line: 1,
                    col: 1,
                }
                .error(message.to_string())
            })
        };
        let first = input(0)?;
        if self.0.len() == 1 {
            let format = self.0[0]
                .extension()
                .and_then(|s| s.to_str())
                .unwrap_or("mw");
            if models && format == "mw" {
                return mw::verify::parse(&first);
            }
            return Document::from_source(&first, format).map(|doc| (doc, vec![]));
        }
        let header = package::parse_header(&first)?;
        let texts = (1..self.0.len())
            .map(input)
            .collect::<Result<Vec<_>, _>>()?;
        let files: Vec<_> = self.0[1..]
            .iter()
            .zip(&texts)
            .map(|(path, text)| (path.file_name().unwrap().to_str().unwrap(), text.as_str()))
            .collect();
        if models {
            return mw::verify::parse_package(&header, &files);
        }
        mw::parse_package(&header, &files).map(|doc| (doc, vec![]))
    }

    pub fn report(&self, e: Diagnostic) -> String {
        let path = self.0.get(e.span.file).unwrap_or(&self.0[0]);
        format!("{}:{e}", path.display())
    }
}

// Resolve all package boundaries before parsing any source.
pub fn discover(root: &Path) -> Result<Vec<Source>, String> {
    let mut sources = Vec::new();
    for group in directories(root)? {
        for dir in directories(&group)? {
            if let Some(source) = Source::directory(&dir)? {
                sources.push(source);
            }
        }
    }
    Ok(sources)
}
