//! Snapshot-local language intelligence. The parser supplies production and
//! recovery boundaries; only the caller-supplied visibility closure is indexed.
mod bindings;
mod completion;
mod symbols;
#[cfg(test)]
mod tests;

use crate::position::range;
use meanwhile_blueprint::mw::{self, SourceAnalysis, SourceItem, SourceRole as Role, TokenKind};
use serde_json::{json, Value};
use std::borrow::Cow;
use symbols::{Pack, Symbol};

pub fn request(method: &str, source: &str, offset: usize, files: &[(&str, &str)]) -> Value {
    let syntax = mw::analyze_source(source);
    let current = Pack::mw(files.first().map_or("", |f| f.0), source, 0, &syntax);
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
    let Some(item) = syntax.items.get(index) else {
        return empty;
    };
    let mut packs = vec![current];
    packs.extend(
        files
            .iter()
            .enumerate()
            .skip(1)
            .map(|(i, (uri, text))| Pack::dependency(uri, text, i)),
    );
    let ctx = Context {
        syntax: &syntax,
        packs: &packs,
        item,
        decl: &packs[0].items[index],
        at,
        editing,
        opens: open_delimiters(&syntax, item, at),
    };
    match method {
        "textDocument/completion" => ctx.complete(offset),
        "textDocument/signatureHelp" => ctx.signature(),
        "textDocument/definition" | "textDocument/hover" if editing => {
            let Some(symbol) = ctx.resolve() else {
                return Value::Null;
            };
            let pack = &packs[symbol.file];
            if method == "textDocument/definition" {
                let Some(span) = symbol.selection else {
                    return Value::Null;
                };
                json!({"uri":pack.uri,"range":range(pack.source,span.start,span.end)})
            } else {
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
            "(" | "{" | "[" => stack.push(i),
            ")" | "}" | "]" => {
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
    editing: bool,
    opens: Vec<usize>,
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
                "(" | "{" | "[" => depth += 1,
                ")" | "}" | "]" if depth == 0 => break,
                ")" | "}" | "]" => depth -= 1,
                "," if depth == 0 => slots.push(i + 1),
                _ => {}
            }
        }
        slots
    }

    fn signature(&self) -> Value {
        let Some(&open) = self
            .opens
            .iter()
            .rev()
            .find(|&&i| self.has(i, Role::Arguments))
        else {
            return Value::Null;
        };
        let Some(call) = self.callable(open) else {
            return Value::Null;
        };
        if call.kind == "capability" {
            return json!({"signatures":[{"label":format!("{}(self: ref)",call.signature),
                "parameters":[{"label":"self: ref"}]}],"activeSignature":0,"activeParameter":0});
        }
        let slots = self.slots(open);
        let position = slots.partition_point(|&i| i <= self.at).saturating_sub(1);
        let current = slots[position];
        let active = if call.kind == "predicate" {
            call.children
                .iter()
                .position(|p| p.name == self.text(current))
                .or_else(|| {
                    let used: std::collections::BTreeSet<_> =
                        slots[..position].iter().map(|&i| self.text(i)).collect();
                    call.children
                        .iter()
                        .position(|p| !used.contains(p.name.as_str()))
                })
        } else {
            Some(position)
        };
        let params: Vec<_> = call
            .children
            .iter()
            .map(|p| json!({"label":p.signature}))
            .collect();
        let mut result = json!({"signatures":[{"label":call.signature,"parameters":params}],"activeSignature":0});
        if let Some(i) = active.filter(|i| *i < params.len()) {
            result["activeParameter"] = json!(i);
        }
        result
    }
}
