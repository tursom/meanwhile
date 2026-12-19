//! MW syntax only. Keep member calls, expressions and statement spans intact
//! until all declarations are available to the resolver.
use super::ir::*;
use super::{builtin, precedence, Diagnostic, SourceItem, SourceRole, Span, Token};
use serde_json::{json, Map, Value};
use std::collections::{BTreeMap, BTreeSet};

mod declarations;
mod expr;
mod statements;
#[cfg(test)]
mod tests;

const MAX_DEPTH: usize = 96;
const MAX_DIAGNOSTICS: usize = 100;
type PResult<T> = Result<T, Diagnostic>;

pub(super) fn parse(tokens: &[Token<'_>]) -> Result<Parsed, Diagnostic> {
    Parser::new(tokens)?.document(None)
}

/// Editor mode only: never publish a partial document as a successful parse.
pub(super) fn recover(tokens: &[Token<'_>]) -> Vec<Diagnostic> {
    let mut errors = Vec::new();
    if let Err(error) = Parser::new(tokens).and_then(|p| p.document(Some(&mut errors))) {
        errors.push(error);
    }
    errors
}

pub(super) fn trace(
    tokens: &[Token<'_>],
    items: &mut Vec<SourceItem>,
    errors: &mut Vec<Diagnostic>,
) {
    if let Err(e) = Parser::new(tokens).and_then(|mut p| {
        p.source_items = Some(items);
        p.document(Some(errors))
    }) {
        errors.push(e);
    }
}

fn plain(value: impl Into<Value>) -> Node {
    Node::Json(value.into())
}

fn object<const N: usize>(entries: [(&str, Node); N]) -> Object {
    entries
        .into_iter()
        .map(|(k, v)| (k.to_owned(), v))
        .collect()
}

use crate::is_identifier as is_ident;

fn digits(s: &str) -> bool {
    !s.is_empty() && s.bytes().all(|b| b.is_ascii_digit())
}

struct Parser<'t, 'a> {
    tokens: &'t [Token<'a>],
    pos: usize,
    eof: Token<'a>,
    parsed: Parsed,
    reactions: usize,
    // query() consumes its own opening brace. Only that brace can
    // introduce a guide, not a record or match later in the query.
    query_open: Option<String>,
    query_guide: Object,
    note_condition: bool,
    qualifier_budget: usize,
    // A malformed declaration must not reserve field names during recovery.
    pending: BTreeMap<String, Span>,
    source_items: Option<&'t mut Vec<SourceItem>>,
}

impl<'t, 'a> Parser<'t, 'a> {
    fn new(tokens: &'t [Token<'a>]) -> PResult<Self> {
        let Some(mut eof) = tokens.last().copied() else {
            let origin = Span {
                line: 1,
                col: 1,
                start: 0,
                end: 0,
            };
            return Err(origin.error("expected 'pack', got 'end of file'"));
        };
        eof.text = "";
        Ok(Self {
            tokens,
            pos: 0,
            eof,
            parsed: Parsed {
                header: json!({"format": "meanwhile.blueprint/2"}),
                locations: BTreeMap::from([(String::new(), tokens[0].span)]),
                declarations: Vec::new(),
                members: Vec::new(),
            },
            reactions: 0,
            query_open: None,
            query_guide: Object::new(),
            note_condition: false,
            qualifier_budget: 8 << 20,
            pending: BTreeMap::new(),
            source_items: None,
        })
    }

    fn begin_item(&mut self) {
        if let Some(items) = &mut self.source_items {
            items.push(SourceItem {
                tokens: self.pos..self.pos,
                complete: false,
                roles: Vec::new(),
            });
        }
    }

    fn end_item(&mut self, complete: bool) {
        if let Some(item) = self
            .source_items
            .as_mut()
            .and_then(|items| items.last_mut())
        {
            item.tokens.end = self.pos;
            item.complete = complete;
            if !complete {
                item.roles
                    .truncate(item.roles.partition_point(|(at, _)| *at <= self.pos));
            }
        }
    }

    fn note(&mut self, role: SourceRole) {
        if let Some(item) = self
            .source_items
            .as_mut()
            .and_then(|items| items.last_mut())
        {
            item.roles.push((self.pos, role));
        }
    }

    fn reference(&mut self, role: SourceRole) -> PResult<String> {
        self.note(role);
        self.name()
    }

    fn peek(&self, offset: usize) -> Token<'a> {
        self.tokens
            .get(self.pos + offset)
            .copied()
            .unwrap_or(self.eof)
    }

    fn here(&self) -> Token<'a> {
        self.peek(0)
    }

    fn text(&self) -> &'a str {
        self.here().text
    }

    fn eat(&mut self, text: &str) -> bool {
        if self.text() != text {
            return false;
        }
        // A selector requires an identifier. In `note when expr: STRING`
        // leave the final colon for the enclosing note production.
        if self.note_condition && text == ":" && self.peek(1).kind == super::TokenKind::String {
            return false;
        }
        self.pos += 1;
        true
    }

    fn expect(&mut self, text: &str) -> PResult<()> {
        if self.eat(text) {
            if text == "{" {
                if let Some(path) = self.query_open.take() {
                    self.query_guide = self.operation_guide(&path, false)?;
                }
            }
            return Ok(());
        }
        let got = match self.text() {
            "" => "'end of file'".to_owned(),
            s if s.contains('\'') && !s.contains('"') => format!("{s:?}"),
            s => format!("'{}'", s.replace('\\', "\\\\").replace('\'', "\\'")),
        };
        Err(self
            .here()
            .span
            .error(format!("expected '{text}', got {got}")))
    }

    fn ident(&mut self) -> PResult<&'a str> {
        let t = self.here();
        if !is_ident(t.text) {
            return Err(t.span.error("expected identifier"));
        }
        if t.text.len() > 128 {
            return Err(t.span.error("identifier exceeds 128 UTF-8 bytes"));
        }
        self.pos += 1;
        Ok(t.text)
    }

    fn path(&mut self) -> PResult<String> {
        let mut path = self.ident()?.to_owned();
        while self.eat(".") {
            path.push('.');
            path.push_str(self.ident()?);
        }
        Ok(path)
    }

    fn name(&mut self) -> PResult<String> {
        // Dots are package separators only when followed by a :: qualifier.
        let start = self.pos;
        let mut name = self.path()?;
        if self.eat("::") {
            if !name.is_ascii() {
                return Err(self.tokens[start].span.error("package names must be ASCII"));
            }
            name.push('.');
            name.push_str(self.ident()?);
        } else if self.pos != start + 1 {
            self.pos = start + 1;
            name.truncate(self.tokens[start].text.len());
        }
        Ok(name)
    }

    fn uint(&mut self, maximum: u64) -> PResult<u64> {
        let t = self.here();
        let n = (t.text.len() <= 20 && digits(t.text))
            .then(|| t.text.parse::<u64>().ok())
            .flatten()
            .filter(|n| *n <= maximum)
            .ok_or_else(|| t.span.error(format!("expected integer in 0..{maximum}")))?;
        self.pos += 1;
        Ok(n)
    }

    fn count(&mut self) -> PResult<u32> {
        Ok(self.uint(u32::MAX.into())? as u32)
    }

    fn integer(&mut self) -> PResult<i64> {
        if self.eat("-") {
            // Negate before narrowing so -2^63 is representable.
            Ok(-i128::from(self.uint(1 << 63)?) as i64)
        } else {
            Ok(self.uint(i64::MAX as u64)? as i64)
        }
    }

    fn string(&mut self) -> PResult<String> {
        let t = self.here();
        let normalized;
        let raw = if let Some(rest) = t.text.strip_prefix('\'') {
            let inner = rest
                .strip_suffix('\'')
                .ok_or_else(|| t.span.error("invalid string"))?;
            normalized = format!("\"{}\"", inner.replace("\\'", "'").replace('"', "\\\""));
            &normalized
        } else if t.text.starts_with('"') {
            t.text
        } else {
            return Err(t.span.error("expected string"));
        };
        self.pos += 1;
        serde_json::from_str(raw).map_err(|_| t.span.error("invalid string"))
    }

    /// Comma-separated items, allowing an empty list or a trailing comma.
    fn items(
        &mut self,
        end: &str,
        mut item: impl FnMut(&mut Self, Token<'a>) -> PResult<()>,
    ) -> PResult<()> {
        while !self.eat(end) {
            item(self, self.here())?;
            if self.eat(end) {
                break;
            }
            self.expect(",")?;
        }
        Ok(())
    }

    fn literal(&mut self, depth: usize) -> PResult<Value> {
        match self.text() {
            "[" => {
                if depth >= MAX_DEPTH {
                    return Err(self.here().span.error("source nesting limit exceeded"));
                }
                self.pos += 1;
                let mut values = Vec::new();
                self.items("]", |p, _| {
                    values.push(p.literal(depth + 1)?);
                    Ok(())
                })?;
                Ok(Value::Array(values))
            }
            s if s.starts_with(['\'', '"']) => Ok(self.string()?.into()),
            s @ ("true" | "false" | "null") => {
                self.pos += 1;
                Ok(if s == "null" {
                    Value::Null
                } else {
                    Value::Bool(s == "true")
                })
            }
            _ if self.peek(usize::from(self.text() == "-")).kind == super::TokenKind::Float => {
                let negative = self.eat("-");
                let t = self.here();
                self.pos += 1;
                let x = t
                    .text
                    .parse::<f64>()
                    .ok()
                    .filter(|x| x.is_finite())
                    .ok_or_else(|| t.span.error("expected finite float"))?;
                Ok(if negative && x != 0.0 { -x } else { x }.into())
            }
            _ => Ok(self.integer()?.into()),
        }
    }

    fn type_name(&mut self) -> PResult<String> {
        let mut lists = 0;
        while self.text() == "[" {
            if lists >= MAX_DEPTH {
                return Err(self.here().span.error("source nesting limit exceeded"));
            }
            self.pos += 1;
            lists += 1;
        }
        let mut name = self.reference(SourceRole::Type)?;
        if matches!(name.as_str(), "node" | "edge") {
            name = format!("ref({name})");
        }
        loop {
            if self.eat("?") {
                name = format!("optional({name})");
            }
            if lists == 0 {
                self.note(SourceRole::TypeEnd);
                return Ok(name);
            }
            self.expect("]")?;
            name = format!("list({name})");
            lists -= 1;
        }
    }

    fn mark(&mut self, path: String, span: Span) -> PResult<()> {
        if let Some(first) = self
            .parsed
            .locations
            .get(&path)
            .or_else(|| self.pending.get(&path))
        {
            return Err(span.error(format!(
                "duplicate {path} (first at {}:{})",
                first.line, first.col
            )));
        }
        self.pending.insert(path, span);
        Ok(())
    }
}
