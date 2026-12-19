//! The tool-side pack.toml profile: two tables, single-line strings and decimal
//! versions. No filesystem access, dependency resolution or executable options.
use crate::mw::{Diagnostic, Span};
use std::collections::BTreeSet;
use std::path::PathBuf;

/// Private SDK envelope. Paths are inert here; only `mwc --sdk parse` may
/// resolve an explicit package path. Never serialize these into BlueprintDoc.
#[derive(Default, serde::Deserialize)]
pub struct SourcePaths {
    pub package_path: Option<PathBuf>,
    #[serde(default)]
    pub source_files: Vec<PathBuf>,
}

impl SourcePaths {
    pub fn decode(line: &str) -> Result<Self, String> {
        serde_json::from_str(line).map_err(|e| e.to_string())
    }

    pub fn output(doc: &crate::mw::Document, paths: &[PathBuf]) -> String {
        if paths.is_empty() {
            return doc.authoring_json();
        }
        #[derive(serde::Serialize)]
        struct Output<'a> {
            #[serde(flatten)]
            document: &'a crate::mw::Document,
            source_files: &'a [PathBuf],
        }
        serde_json::to_string(&Output {
            document: doc,
            source_files: paths,
        })
        .unwrap()
    }

    pub fn error(index: usize, error: Diagnostic, paths: &[PathBuf]) -> String {
        let mut diagnostic = serde_json::json!(&error);
        if let Some(path) = paths.get(error.span.file) {
            diagnostic["filename"] = path.to_string_lossy().as_ref().into();
        }
        serde_json::json!([index, diagnostic]).to_string()
    }
}

#[derive(Debug, Clone)]
pub struct Header {
    pub name: String,
    pub version: u32,
    pub name_span: Span,
    pub dependencies: Vec<(String, u32, Span)>,
}

fn trim(text: &str) -> &str {
    text.trim_matches([' ', '\t'])
}

fn package_id(name: &str) -> bool {
    name.is_ascii()
        && name
            .split('.')
            .all(|part| part.len() <= 128 && crate::is_identifier(part))
}

// Consume one complete quoted TOML scalar. A '#' inside a string is not a comment.
fn quoted(text: &str) -> Option<(String, &str)> {
    let mut chars = text.chars();
    let quote = chars.next()?;
    if !matches!(quote, '\'' | '"') {
        return None;
    }
    let mut result = String::new();
    while let Some(c) = chars.next() {
        if c == quote {
            return Some((result, chars.as_str()));
        }
        if quote == '\'' || c != '\\' {
            result.push(c);
            continue;
        }
        result.push(match chars.next()? {
            'b' => '\u{8}',
            't' => '\t',
            'n' => '\n',
            'f' => '\u{c}',
            'r' => '\r',
            c @ ('"' | '\\') => c,
            c @ ('u' | 'U') => {
                let mut n = 0;
                for _ in 0..if c == 'u' { 4 } else { 8 } {
                    n = n * 16 + chars.next()?.to_digit(16)?;
                }
                char::from_u32(n)?
            }
            _ => return None,
        });
    }
    None
}

fn version(text: &str, span: Span) -> Result<u32, Diagnostic> {
    let value = trim(text.split('#').next().unwrap());
    if value.bytes().all(|b| b.is_ascii_digit()) && (value == "0" || !value.starts_with('0')) {
        if let Ok(n) = value.parse() {
            return Ok(n);
        }
    }
    Err(span.error("expected a decimal u32 package version, e.g. 1"))
}

fn finished(tail: &str) -> bool {
    let tail = trim(tail);
    tail.is_empty() || tail.starts_with('#')
}

pub fn parse_header(text: &str) -> Result<Header, Diagnostic> {
    let mut name = None;
    let mut number = None;
    let mut dependencies = Vec::new();
    let mut tables = BTreeSet::new();
    let mut keys = BTreeSet::new();
    let mut table = "";
    let mut offset = 0;
    let mut package = Span {
        start: 0,
        end: 0,
        line: 1,
        col: 1,
        file: 0,
    };
    if text.len() > 1 << 20 {
        return Err(package.error("pack.toml exceeds 1 MiB"));
    }
    for (index, raw) in text.split_inclusive('\n').enumerate() {
        let line = raw
            .strip_suffix("\r\n")
            .or_else(|| raw.strip_suffix('\n'))
            .unwrap_or(raw);
        let body = trim(line);
        let start = offset + line.len() - line.trim_start_matches([' ', '\t']).len();
        let span = Span {
            start,
            end: start + body.len(),
            line: index + 1,
            col: start - offset + 1,
            file: 0,
        };
        offset += raw.len();
        if line
            .chars()
            .any(|c| matches!(c, '\0'..='\u{8}' | '\u{b}'..='\u{1f}' | '\u{7f}'))
        {
            return Err(span.error("control character in pack.toml"));
        }
        if finished(body) {
            continue;
        }
        if let Some(section) = body.strip_prefix('[') {
            let Some((id, tail)) = section.split_once(']') else {
                return Err(span.error("expected closing ']' in pack.toml"));
            };
            table = trim(id);
            if !matches!(table, "package" | "dependencies") || !finished(tail) {
                return Err(span.error("expected [package] or [dependencies]"));
            }
            if !tables.insert(table) {
                return Err(span.error(format!("duplicate table [{table}]")));
            }
            if table == "package" {
                package = span;
            }
            keys.clear();
            continue;
        }
        let Some((raw_key, value)) = body.split_once('=') else {
            return Err(span.error("expected key = value in pack.toml"));
        };
        let raw_key = trim(raw_key);
        let key = if let Some((key, "")) = quoted(raw_key) {
            key
        } else if raw_key.contains('.') {
            return Err(span.error("quote dotted dependency names, e.g. \"std.math\" = 1"));
        } else {
            raw_key.to_owned()
        };
        let key_span = Span {
            end: start + raw_key.len(),
            ..span
        };
        if !keys.insert(key.clone()) {
            return Err(key_span.error(format!("duplicate key {key}")));
        }
        let value = trim(value);
        let before = &body[..body.len() - value.len()];
        let at = Span {
            start: start + before.len(),
            col: span.col + before.chars().count(),
            ..span
        };
        match (table, key.as_str()) {
            ("package", "version") => number = Some(version(value, at)?),
            ("package", "name" | "title" | "description" | "license") => {
                let Some((s, tail)) = quoted(value).filter(|(_, tail)| finished(tail)) else {
                    return Err(at.error("expected a single-line TOML string"));
                };
                if key == "name" {
                    if !package_id(&s) {
                        return Err(at.error("invalid package name"));
                    }
                    name = Some((
                        s,
                        Span {
                            end: span.end - tail.len(),
                            ..at
                        },
                    ));
                }
            }
            ("dependencies", _) => {
                if !package_id(&key) {
                    return Err(key_span.error("invalid dependency name"));
                }
                dependencies.push((key, version(value, at)?, key_span));
            }
            ("", _) => return Err(span.error("expected [package] or [dependencies]")),
            _ => return Err(key_span.error(format!("unknown field {table}.{key}"))),
        }
    }
    let (name, name_span) = name.ok_or_else(|| package.error("missing package.name"))?;
    Ok(Header {
        name,
        name_span,
        dependencies,
        version: number.ok_or_else(|| package.error("missing package.version"))?,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn manifest_preserves_order_and_byte_offsets() {
        let text = "[package]\r\ntitle = '距离 # 1'\r\n name = \"demo.survey\" # hi\nversion = 7\n[dependencies]\n\"z.dep\" = 2\nbase = 1";
        let h = parse_header(text).unwrap();
        assert_eq!(h.version, 7);
        assert_eq!(&text[h.name_span.start..h.name_span.end], "\"demo.survey\"");
        assert_eq!(h.dependencies[0].0, "z.dep");
        assert_eq!(h.dependencies[1].2.line, 7);
    }

    #[test]
    fn rejects_ambiguous_and_invalid_fields() {
        let good = "[package]\nname='base'\nversion=1\n";
        assert!(parse_header(&good.replace("base", &"x".repeat(129))).is_err());
        for tail in [
            "foo=1",
            "title=42",
            "[package]",
            "version=2",
            "[dependencies]\nz.dep=1",
            "[dependencies]\nz=1\n'z'=2",
            "[sources]",
        ] {
            assert!(parse_header(&format!("{good}{tail}")).is_err(), "{tail}");
        }
        for bad in ["-1", "01", "1.0", "'1'", "4294967296", "", "latest"] {
            assert_eq!(
                parse_header(&good.replace("=1", &format!("={bad}")))
                    .unwrap_err()
                    .span
                    .line,
                3
            );
        }
    }
}
