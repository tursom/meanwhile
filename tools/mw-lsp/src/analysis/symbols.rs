//! Index source declarations, not expanded/compiled actions. A symbol is owned
//! by a snapshot; a missing span is distinct from a definition at byte zero.
use super::*;
use meanwhile_blueprint::mw::{Document, Span};
use std::sync::LazyLock;

// Builtins have signatures, but deliberately no source locations.
pub(super) static ENDPOINTS: LazyLock<[Symbol; 2]> = LazyLock::new(|| {
    ["source", "target"].map(|name| Symbol {
        kind: "fn",
        name: name.into(),
        owner: Some("edge".into()),
        signature: format!("edge.{name}() -> node"),
        ty: "node".into(),
        complete: true,
        ..Symbol::default()
    })
});

#[derive(Clone, Default)]
pub(super) struct Symbol {
    pub file: usize,
    pub kind: &'static str,
    pub name: String,
    pub owner: Option<String>,
    // Declared type, component target, or function result. Empty if unknown.
    pub ty: String,
    pub signature: String,
    pub children: Vec<Symbol>,
    pub selection: Option<Span>,
    whole: Option<Span>,
    pub complete: bool,
}

impl Symbol {
    pub fn local(name: &str, ty: &str, selection: Option<Span>) -> Self {
        Self {
            kind: "value",
            name: name.into(),
            ty: ty.into(),
            signature: if ty.is_empty() {
                format!("let {name}")
            } else {
                format!("{name}: {ty}")
            },
            selection,
            ..Self::default()
        }
    }

    pub fn outline(&self, lines: &crate::position::Lines<'_>) -> Option<Value> {
        let span = self.whole?;
        let name = self.selection?;
        let kind = match self.kind {
            "pack" => 4,
            "guide" => 19,
            "use" => 2,
            "component" => 5,
            "facet" => 23,
            "event" | "on" => 24,
            "enum" | "extend" => 10,
            "field" => 8,
            "parameter" | "value" => 13,
            "index" => 20,
            _ if self.owner.is_some() => 6,
            _ => 12,
        };
        let title = match self.kind {
            "on" => format!("on {}", self.name),
            "extend" => format!("extend enum {}", self.name),
            _ => self.name.clone(),
        };
        let children: Vec<_> = self
            .children
            .iter()
            .filter_map(|s| s.outline(lines))
            .collect();
        Some(json!({"name":title, "detail":self.signature,"kind":kind,
            "range":lines.range(span.start,span.end), "selectionRange":lines.range(name.start,name.end),
            "children":children}))
    }
}

pub(super) struct Pack<'a> {
    pub source: &'a str,
    pub id: String,
    pub version: String,
    // In MW files this is parallel to SourceAnalysis.items, even for errors.
    pub items: Vec<Symbol>,
}

impl<'a> Pack<'a> {
    pub fn mw(source: &'a str, file: usize, syntax: &SourceAnalysis<'_>) -> Self {
        let mut pack = Self {
            source,
            id: String::new(),
            version: String::new(),
            items: Vec::new(),
        };
        for item in &syntax.items {
            let sym = declaration(syntax, item, file);
            if sym.kind == "pack" && item.complete {
                pack.id.clone_from(&sym.name);
                pack.version = syntax.tokens[item.tokens.end - 1].text.into();
            }
            pack.items.push(sym);
        }
        pack
    }

    pub fn dependency(input: &File<'a>, file: usize) -> Self {
        let source = input.text;
        let mut pack = Self {
            source,
            id: String::new(),
            version: String::new(),
            items: Vec::new(),
        };
        match input.kind {
            Kind::Manifest(header) => {
                if let Some(header) = header {
                    pack.id.clone_from(&header.name);
                    pack.version = header.version.to_string();
                    pack.items.push(Symbol {
                        file,
                        kind: "pack",
                        name: pack.id.clone(),
                        signature: format!("{} @{}", pack.id, pack.version),
                        selection: Some(header.name_span),
                        complete: true,
                        ..Symbol::default()
                    });
                }
                return pack;
            }
            Kind::Member(n) => return Self::mw(source, file, &mw::analyze_member_at(source, n)),
            Kind::Standalone => (),
        }
        let format = input
            .uri
            .rsplit('.')
            .next()
            .unwrap_or_default()
            .to_ascii_lowercase();
        if !matches!(format.as_str(), "yaml" | "yml" | "json") {
            return Self::mw(source, file, &mw::analyze_source(source));
        }
        let Ok(doc) = Document::from_source(source, &format) else {
            return pack;
        };
        let Some(version) = doc.doc["pack"]["version"].as_u64() else {
            return pack;
        };
        pack.id = doc.id().into();
        pack.version = version.to_string();
        // Blueprint predicate maps do not carry MW's ordered fn signatures.
        // Never invent positional argument order from a sorted map.
        for (section, kind, keys) in [
            ("components", "component", "fields"),
            ("occurrences", "event", "fields"),
            ("indexes", "index", ""),
            ("extension_points", "hook", "params"),
            ("views", "view", "params"),
            ("queries", "query", "params"),
            ("enums", "enum", ""),
        ] {
            let Some(decls) = doc.doc[section].as_object() else {
                continue;
            };
            for (name, spec) in decls {
                let mut symbol = Symbol {
                    file,
                    kind,
                    name: name.clone(),
                    signature: format!("{kind} {name}"),
                    children: mapped_children(file, &spec[keys], keys == "params"),
                    complete: true,
                    ..Symbol::default()
                };
                if matches!(kind, "event" | "hook") {
                    let labels: Vec<_> = symbol
                        .children
                        .iter()
                        .map(|s| s.signature.as_str())
                        .collect();
                    symbol
                        .signature
                        .push_str(&format!("({})", labels.join(", ")));
                }
                pack.items.push(symbol);
            }
        }
        if let Some(focus) = doc.doc["guide"].get("focus") {
            pack.items.push(Symbol {
                file,
                kind: "guide",
                children: mapped_children(file, focus, true),
                complete: true,
                ..Symbol::default()
            });
        }
        pack
    }
}

fn mapped_children(file: usize, map: &Value, params: bool) -> Vec<Symbol> {
    let mut children = Vec::new();
    if let Some(entries) = map.as_object() {
        for (name, spec) in entries {
            let Some(ty) = spec.as_str().or_else(|| spec["type"].as_str()) else {
                continue;
            };
            let ty = mw_type(ty);
            children.push(Symbol {
                file,
                kind: if params { "parameter" } else { "field" },
                name: name.clone(),
                signature: format!("{name}: {ty}"),
                ty,
                complete: true,
                ..Symbol::default()
            });
        }
    }
    children
}

fn mw_type(ty: &str) -> String {
    let mut ty = ty;
    let mut suffix = Vec::new();
    while let Some(inner) = ty.strip_suffix(')') {
        if let Some(list) = inner.strip_prefix("list(") {
            suffix.push(']');
            ty = list;
        } else if let Some(opt) = inner.strip_prefix("optional(") {
            suffix.push('?');
            ty = opt;
        } else {
            break;
        }
    }
    let mut name = "[".repeat(suffix.iter().filter(|c| **c == ']').count());
    match ty {
        "ref(node)" => name.push_str("node"),
        "ref(edge)" => name.push_str("edge"),
        _ => {
            if let Some((pack, id)) = ty.rsplit_once('.') {
                name.push_str(&format!("{pack}::{id}"))
            } else {
                name.push_str(ty)
            }
        }
    }
    name.extend(suffix.into_iter().rev());
    name
}

fn declaration(syntax: &SourceAnalysis<'_>, item: &SourceItem, file: usize) -> Symbol {
    let tokens = &syntax.tokens;
    let start = item.tokens.start;
    let end = item.tokens.end;
    let text = |i: usize| tokens.get(i).map_or("", |t| t.text);
    let span = |i: usize, j: usize| Span {
        end: tokens[j - 1].span.end,
        ..tokens[i].span
    };
    let joined = |i: usize, j: usize| tokens[i..j].iter().map(|t| t.text).collect::<String>();
    let at = |role| item.roles.iter().find(|(_, r)| *r == role).map(|(i, _)| *i);
    let kind = match text(start) {
        "pack" => "pack",
        "use" => "use",
        "component" => "component",
        "facet" => "facet",
        "index" => "index",
        "enum" | "open" => "enum",
        "extend" => "extend",
        "event" => "event",
        "hook" => "hook",
        "action" => "action",
        "node" | "edge" => {
            let Some(i) = at(Role::Entity).filter(|&i| i < end) else {
                return Symbol::default();
            };
            return Symbol {
                file,
                complete: item.complete,
                whole: Some(span(start, end)),
                ..Symbol::local(text(i), text(start), Some(tokens[i].span))
            };
        }
        "fn" | "native" => "fn",
        "on" => "on",
        "view" => "view",
        "query" => "query",
        "guide" => "guide",
        _ => return Symbol::default(),
    };
    let first = start
        + match text(start) {
            "guide" => 0,
            "extend" | "open" | "native" => 2,
            _ => 1,
        };
    let mut sym = Symbol {
        file,
        kind,
        complete: item.complete,
        ..Symbol::default()
    };
    if first >= end || tokens[first].kind != TokenKind::Identifier {
        return sym;
    }
    let mut last = first;
    if matches!(kind, "pack" | "use" | "extend" | "on") {
        while last + 2 < end
            && matches!(text(last + 1), "." | "::")
            && tokens[last + 2].kind == TokenKind::Identifier
        {
            last += 2;
        }
    }
    sym.name = joined(first, last + 1);
    sym.selection = Some(span(first, last + 1));
    sym.whole = Some(span(start, end));
    sym.owner = at(Role::Owner)
        .filter(|i| *i < end)
        .map(|i| text(i).to_owned());
    let header = at(Role::Body).unwrap_or(end).min(end);
    if kind == "component" && text(first + 1) == "on" && first + 2 < end {
        sym.ty = text(first + 2).into();
    }
    // Render significant source tokens only: never interpret a comment as markup.
    for i in start..header {
        if i > start
            && !matches!(text(i), "(" | ")" | ":" | "," | "." | "::" | "]" | "?")
            && !matches!(text(i - 1), "(" | "." | "::" | "[" | "@")
        {
            sym.signature.push(' ');
        }
        sym.signature.push_str(text(i));
    }
    let mut pending = None;
    for &(i, role) in &item.roles {
        match role {
            Role::Field | Role::Parameter => pending = Some((i, role)),
            Role::FieldEnd if i <= end => {
                if let Some(field) = sym.children.last_mut() {
                    if let Some(whole) = field.whole.as_mut() {
                        whole.end = tokens[i - 1].span.end;
                    }
                }
            }
            Role::TypeEnd => {
                let Some((key, r)) = pending.take() else {
                    if kind == "fn" && i <= header {
                        if let Some(arrow) = (first..i).find(|&j| text(j) == "->") {
                            sym.ty = joined(arrow + 1, i);
                        }
                    }
                    continue;
                };
                if i > end || i <= key + 2 {
                    continue;
                }
                let name = text(key);
                let ty = joined(key + 2, i);
                sym.children.push(Symbol {
                    file,
                    kind: if r == Role::Field || kind == "event" {
                        "field"
                    } else {
                        "parameter"
                    },
                    name: name.into(),
                    signature: format!("{name}: {ty}"),
                    ty,
                    whole: Some(span(key, i)),
                    selection: Some(tokens[key].span),
                    complete: true,
                    ..Symbol::default()
                });
            }
            _ => {}
        }
    }
    sym
}
