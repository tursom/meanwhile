//! Snapshot-local language intelligence. The parser supplies production and
//! recovery boundaries; only the caller-supplied visibility closure is indexed.
mod bindings;
mod completion;
mod guide;
mod symbols;
#[cfg(test)]
mod tests;

use crate::position::range;
pub use guide::TOKEN_TYPES;
use meanwhile_blueprint::mw::{self, SourceAnalysis, SourceItem, SourceRole as Role, TokenKind};
use meanwhile_blueprint::package::Header;
use serde_json::{json, Value};
use std::borrow::Cow;
use symbols::{Pack, Symbol};

#[derive(Clone, Copy)]
pub enum Kind<'a> {
    Standalone,
    Manifest(Option<&'a Header>),
    Member(usize),
}

pub struct File<'a> {
    pub uri: &'a str,
    pub text: &'a str,
    pub group: usize,
    pub kind: Kind<'a>,
}

fn location(files: &[File], symbol: &Symbol) -> Value {
    let Some(span) = symbol.selection else {
        return Value::Null;
    };
    let file = &files[symbol.file];
    json!({"uri":file.uri,"range":range(file.text,span.start,span.end)})
}

fn manifest_request(method: &str, offset: usize, files: &[File], header: Option<&Header>) -> Value {
    let Some(header) = header else {
        return Value::Null;
    };
    let Some((id, version, span)) = header
        .dependencies
        .iter()
        .find(|(_, _, s)| s.start <= offset && offset <= s.end)
    else {
        return Value::Null;
    };
    if method == "textDocument/hover" {
        return json!({"contents":{"kind":"plaintext","value":format!("{id} @{version}")},
            "range":range(files[0].text,span.start,span.end)});
    }
    if method == "textDocument/definition" {
        for (i, file) in files
            .iter()
            .enumerate()
            .filter(|(_, f)| f.group != 0 && !matches!(f.kind, Kind::Member(_)))
        {
            let pack = Pack::dependency(file, i);
            if &pack.id == id && pack.version == version.to_string() {
                if let Some(symbol) = pack.items.iter().find(|s| s.kind == "pack") {
                    return location(files, symbol);
                }
            }
        }
    }
    Value::Null
}

pub fn request(method: &str, offset: usize, files: &[File]) -> Value {
    let Some(first) = files.first() else {
        return Value::Null;
    };
    let source = first.text;
    let syntax = match first.kind {
        Kind::Manifest(header) => return manifest_request(method, offset, files, header),
        Kind::Member(n) => mw::analyze_member_at(source, n),
        Kind::Standalone => mw::analyze_source(source),
    };
    if method == "textDocument/semanticTokens/full" {
        return guide::semantic_tokens(source, &syntax);
    }
    let current = Pack::mw(source, 0, &syntax);
    if method == "textDocument/documentSymbol" {
        let lines = crate::position::Lines::new(source);
        return Value::Array(
            current
                .items
                .iter()
                .filter(|s| s.complete)
                .filter_map(|s| s.outline(&lines))
                .collect(),
        );
    }
    let completion = method == "textDocument/completion";
    let empty = if completion { json!([]) } else { Value::Null };
    let tokens = &syntax.tokens;
    if !source.is_char_boundary(offset)
        || offset > tokens.last().unwrap().span.start
        || syntax
            .comments
            .iter()
            .any(|t| t.span.start <= offset && offset <= t.span.end)
    {
        return empty;
    }
    let at = tokens.partition_point(|t| {
        t.span.end < offset
            || (t.span.end == offset && !matches!(t.kind, TokenKind::Identifier | TokenKind::Eof))
    });
    let t = tokens[at];
    if t.kind == TokenKind::String && offset >= t.span.start {
        return empty;
    }
    let editing = t.kind == TokenKind::Identifier && t.span.start <= offset;
    let index = syntax
        .items
        .partition_point(|item| tokens[item.tokens.start].span.start <= offset)
        .saturating_sub(1);
    // Keep the current declaration list first (parallel to syntax.items).
    // Symbol.file indexes the physical snapshots; bindings index packages.
    let mut packs = vec![current];
    for (i, file) in files.iter().enumerate().skip(1) {
        let other = Pack::dependency(file, i);
        if file.group != files[i - 1].group {
            packs.push(other);
        } else {
            let pack = packs.last_mut().unwrap();
            if matches!(file.kind, Kind::Manifest(_)) {
                pack.id = other.id;
                pack.version = other.version;
            }
            pack.items.extend(other.items);
        }
    }
    let member = matches!(first.kind, Kind::Member(_));
    if member && completion && at == 0 {
        return completion::member_start(source, &packs[0], offset, editing.then_some(t.span));
    }
    let Some(item) = syntax.items.get(index) else {
        return empty;
    };
    let ctx = Context {
        syntax: &syntax,
        packs: &packs,
        item,
        decl: &packs[0].items[index],
        at,
        member,
        editing,
        opens: open_delimiters(&syntax, item, at),
        guide: guide::block(&syntax, item),
    };
    match method {
        "textDocument/completion" => ctx.complete(offset),
        "textDocument/signatureHelp" => ctx.signature(),
        "textDocument/definition" | "textDocument/hover" if editing => {
            let Some(symbol) = ctx.resolve() else {
                return Value::Null;
            };
            if method == "textDocument/definition" {
                location(files, &symbol)
            } else {
                let pack = &packs[files[symbol.file].group];
                let mut description = symbol.signature.clone();
                if !pack.id.is_empty() {
                    description.push_str(&format!("\n{} @{}", pack.id, pack.version));
                }
                json!({"contents":{"kind":"plaintext","value":description},"range":range(source,t.span.start,t.span.end)})
            }
        }
        _ => empty,
    }
}

fn open_delimiters(syntax: &SourceAnalysis<'_>, item: &SourceItem, at: usize) -> Vec<usize> {
    let mut stack = Vec::new();
    for (i, token) in syntax
        .tokens
        .iter()
        .enumerate()
        .take(at)
        .skip(item.tokens.start)
    {
        match token.text {
            "(" | "{" | "[" | "-[" => stack.push(i),
            ")" | "}" | "]" | "]->" => {
                stack.pop();
            }
            _ => {}
        }
    }
    stack
}

struct Context<'a> {
    syntax: &'a SourceAnalysis<'a>,
    packs: &'a [Pack<'a>],
    item: &'a SourceItem,
    decl: &'a Symbol,
    at: usize,
    member: bool,
    editing: bool,
    opens: Vec<usize>,
    guide: Option<std::ops::Range<usize>>,
}

type Binding<'a> = Cow<'a, Symbol>;

fn unique<T>(mut iter: impl Iterator<Item = T>) -> Option<T> {
    let first = iter.next()?;
    iter.next().is_none().then_some(first)
}

impl<'a> Context<'a> {
    fn text(&self, i: usize) -> &'a str {
        self.syntax.tokens.get(i).map_or("", |t| t.text)
    }
    fn before(&self, i: usize) -> &'a str {
        i.checked_sub(1).map_or("", |j| self.text(j))
    }

    fn has(&self, i: usize, role: Role) -> bool {
        let roles = &self.item.roles;
        let pos = roles.partition_point(|(at, _)| *at < i);
        roles[pos..]
            .iter()
            .take_while(|(at, _)| *at == i)
            .any(|(_, r)| *r == role)
    }

    fn last(&self, until: usize, role: Role) -> Option<usize> {
        self.item
            .roles
            .iter()
            .rev()
            .find(|(i, r)| *i <= until && *r == role)
            .map(|(i, _)| *i)
    }

    // Split only at the active delimiter's level. Nested calls, records and
    // strings containing commas never consume an outer argument slot.
    fn slots(&self, open: usize) -> Vec<usize> {
        let mut slots = vec![open + 1];
        let mut depth = 0usize;
        for i in open + 1..self.item.tokens.end {
            match self.text(i) {
                "(" | "{" | "[" | "-[" => depth += 1,
                ")" | "}" | "]" | "]->" if depth == 0 => break,
                ")" | "}" | "]" | "]->" => depth -= 1,
                "," if depth == 0 => slots.push(i + 1),
                _ => {}
            }
        }
        slots
    }

    fn signature(&self) -> Value {
        if self.opens.last().is_some_and(|&i| self.variant_pattern(i)) {
            return Value::Null;
        }
        let Some(&open) = self.opens.iter().rev().find(|&&i| {
            self.has(i, Role::Arguments)
                || (self.text(i) == "("
                    && matches!(self.before(i), "source" | "target")
                    && self.text(i.saturating_sub(2)) == ".")
        }) else {
            return Value::Null;
        };
        let Some(call) = self.callable(open) else {
            return Value::Null;
        };
        let slots = self.slots(open);
        let position = slots.partition_point(|&i| i <= self.at).saturating_sub(1);
        let params: Vec<_> = call
            .children
            .iter()
            .map(|p| json!({"label":p.signature}))
            .collect();
        let mut result = json!({"signatures":[{"label":call.signature,"parameters":params}],"activeSignature":0});
        if position < params.len() {
            result["activeParameter"] = json!(position);
        }
        result
    }
}
