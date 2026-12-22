//! MW syntax only. Keep member calls, expressions and statement spans intact
//! until all declarations are available to the resolver.
use super::ir::*;
use super::verify::Model;
use super::{builtin, lexer, precedence, Diagnostic, SourceItem, SourceRole, Span, Token};
use serde_json::{json, Map, Value};
use std::collections::{BTreeMap, BTreeSet};

mod declarations;
mod expr;
pub(super) mod generics;
mod statements;
#[cfg(test)]
mod tests;
mod verification;

const MAX_DEPTH: usize = 96;
const MAX_DIAGNOSTICS: usize = 100;
type PResult<T> = Result<T, Diagnostic>;

#[derive(Clone, Copy)]
pub(super) enum Mode<'a> {
    Standalone,
    // Sorted snapshots for related locations; empty during isolated recovery.
    Member(&'a [(&'a str, &'a str)]),
}

/// Only committed declarations and package-wide counters survive EOF. A new
/// parser owns the cursor, lookahead and pending marks for each source.
struct Unit {
    parsed: Parsed,
    model_names: BTreeMap<String, Span>,
    verification_views: BTreeSet<String>,
    initializers: Body,
    reactions: usize,
    qualifier_budget: usize,
    generic_budget: usize,
    templates: generics::Templates,
}

impl Unit {
    fn new(origin: Span) -> Self {
        Self {
            parsed: Parsed {
                header: json!({"format": "meanwhile.blueprint/2"}),
                locations: BTreeMap::from([(String::new(), origin)]),
                declarations: Vec::new(),
                members: Vec::new(),
            },
            model_names: BTreeMap::new(),
            verification_views: BTreeSet::new(),
            initializers: Vec::new(),
            reactions: 0,
            qualifier_budget: 8 << 20,
            generic_budget: 200_000,
            templates: generics::Templates::default(),
        }
    }

    // A package has one initializer, in the same order as its source files.
    // Running it is an explicit transaction, never a side effect of loading.
    fn finish(mut self) -> Parsed {
        if !self.initializers.is_empty() {
            self.parsed.declarations.push(Declaration {
                section: "actions".into(),
                name: "Initialize".into(),
                spec: object([
                    ("params", plain(json!({}))),
                    ("required_perm", plain("write")),
                    ("body", Node::Body(self.initializers)),
                ]),
            });
        }
        self.parsed
    }
}

pub(super) fn parse(tokens: &[Token<'_>]) -> Result<Parsed, Diagnostic> {
    standalone(tokens, None)
}

pub(super) fn standalone(tokens: &[Token<'_>], models: Option<&mut Vec<Model>>) -> PResult<Parsed> {
    let mut unit = Unit::new(tokens.first().map_or(Span::START, |t| t.span));
    let mut parser = Parser::new(tokens, &mut unit, Mode::Standalone)?;
    parser.models = models;
    parser.document(None)?;
    unit.instantiate(Mode::Standalone)?;
    Ok(unit.finish())
}

pub(super) fn package(
    header: &crate::package::Header,
    files: &[(&str, &str)],
    mut models: Option<&mut Vec<Model>>,
) -> PResult<Parsed> {
    let mut unit = Unit::new(header.name_span);
    let parsed = &mut unit.parsed;
    parsed.header["pack"] = json!({"id": header.name, "version": header.version});
    parsed.locations.insert("pack".into(), header.name_span);
    let mut deps = Vec::new();
    for (name, version, span) in &header.dependencies {
        parsed
            .locations
            .insert(format!("requires.{}", deps.len()), *span);
        deps.push(json!({"id": name, "version": version}));
    }
    if !deps.is_empty() {
        parsed.header["requires"] = Value::Array(deps);
    }
    for (index, &(_, source)) in files.iter().enumerate() {
        let tokens = lexer::scan(source, false, index + 1)?;
        let mut parser = Parser::new(&tokens, &mut unit, Mode::Member(files))?;
        parser.models = models.as_deref_mut();
        parser.document(None)?;
    }
    unit.instantiate(Mode::Member(files))?;
    Ok(unit.finish())
}

/// Editor mode only: never publish a partial document as a successful parse.
pub(super) fn recover(tokens: &[Token<'_>], mode: Mode<'_>) -> Vec<Diagnostic> {
    let mut errors = Vec::new();
    trace(tokens, mode, None, &mut errors);
    errors
}

pub(super) fn trace(
    tokens: &[Token<'_>],
    mode: Mode<'_>,
    items: Option<&mut Vec<SourceItem>>,
    errors: &mut Vec<Diagnostic>,
) {
    let mut unit = Unit::new(tokens.first().map_or(Span::START, |t| t.span));
    if let Err(e) = Parser::new(tokens, &mut unit, mode).and_then(|mut p| {
        p.source_items = items;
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

#[derive(Clone, Copy)]
enum ExprContext<'a> {
    Ordinary,
    IndexFilter,
    CollectionSource,
    EdgeFilter(&'a str),
    CollectionItem(&'a str),
}

struct Parser<'t, 'a> {
    tokens: &'t [Token<'a>],
    pos: usize,
    eof: Token<'a>,
    unit: &'t mut Unit,
    mode: Mode<'t>,
    // query() consumes its own opening brace. Only that brace can
    // introduce a guide, not a record or match later in the query.
    query_open: Option<String>,
    query_guide: Object,
    note_condition: bool,
    expr_context: ExprContext<'a>,
    // A malformed declaration must not reserve field names during recovery.
    pending: BTreeMap<String, Span>,
    // Only verify::parse requests models and their synthetic declarations.
    models: Option<&'t mut Vec<Model>>,
    source_items: Option<&'t mut Vec<SourceItem>>,
    // 只在泛型声明的类型位置替换，绝不改写同名字段、变量或字符串。
    type_args: Vec<(String, String)>,
    probing_template: bool,
    used_parameters: BTreeSet<String>,
    field_scope: Option<String>,
    // `value.field` 与枚举符号的词法形状相同；参数和当前块内的绑定优先。
    parameters: BTreeSet<String>,
}

impl<'t, 'a> Parser<'t, 'a> {
    fn new(tokens: &'t [Token<'a>], unit: &'t mut Unit, mode: Mode<'t>) -> PResult<Self> {
        let Some(mut eof) = tokens.last().copied() else {
            return Err(Span::START.error("expected 'pack', got 'end of file'"));
        };
        eof.text = "";
        Ok(Self {
            tokens,
            pos: 0,
            eof,
            unit,
            mode,
            query_open: None,
            query_guide: Object::new(),
            note_condition: false,
            expr_context: ExprContext::Ordinary,
            pending: BTreeMap::new(),
            models: None,
            source_items: None,
            type_args: Vec::new(),
            probing_template: false,
            used_parameters: BTreeSet::new(),
            field_scope: None,
            parameters: BTreeSet::new(),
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
        let name = self.name()?;
        if matches!(role, SourceRole::Component | SourceRole::Type) && self.text() == "<" {
            self.specialization_at(&name, 0, role == SourceRole::Type)
        } else {
            Ok(name)
        }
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
        if t.text.starts_with(super::GENERIC_PREFIX) {
            return Err(t.span.error("reserved specialization identifier"));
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

    // Shared by expressions, match alternatives and typed defaults. Leave
    // event fields, endpoint calls and ordinary qualified calls to primary().
    fn enum_symbol(&mut self) -> PResult<Option<(String, &'a str)>> {
        if self.eat(".") {
            return Ok(Some((String::new(), self.ident()?)));
        }
        if !is_ident(self.text()) || !matches!(self.peek(1).text, "." | "::") {
            return Ok(None);
        }
        let start = self.pos;
        let name = self.name()?;
        if name == "event" || self.text() != "." || self.peek(2).text == "(" {
            self.pos = start;
            return Ok(None);
        }
        self.pos += 1;
        Ok(Some((name, self.ident()?)))
    }

    // Defaults have no expression slot on the wire. Check nominal identity
    // before storing a string; only the compiler has the merged member set.
    fn default_value(&mut self, ty: &str, depth: usize) -> PResult<Value> {
        let ty = ty
            .strip_prefix("optional(")
            .and_then(|s| s.strip_suffix(')'))
            .unwrap_or(ty);
        let span = self.here().span;
        if self.eat("{") {
            if depth >= MAX_DEPTH {
                return Err(span.error("source nesting limit exceeded"));
            }
            let element = ty
                .strip_prefix("map(str,")
                .and_then(|s| s.strip_suffix(')'))
                .ok_or_else(|| span.error("map default requires a Map type"))?;
            let mut values = Map::new();
            self.items("}", |p, token| {
                let key = if token.text.starts_with(['\'', '"']) {
                    p.string()?
                } else {
                    p.ident()?.to_owned()
                };
                p.expect(":")?;
                if values
                    .insert(key, p.default_value(element, depth + 1)?)
                    .is_some()
                {
                    return Err(token.span.error("duplicate map key"));
                }
                Ok(())
            })?;
            return Ok(Value::Object(values));
        }
        if self.eat("[") {
            if depth >= MAX_DEPTH {
                return Err(span.error("source nesting limit exceeded"));
            }
            let element = ty
                .strip_prefix("list(")
                .and_then(|s| s.strip_suffix(')'))
                .ok_or_else(|| span.error("list default requires a list type"))?;
            let mut values = Vec::new();
            self.items("]", |p, _| {
                values.push(p.default_value(element, depth + 1)?);
                Ok(())
            })?;
            return Ok(Value::Array(values));
        }
        let Some((name, member)) = self.enum_symbol()? else {
            return self.literal();
        };
        if ty.contains('(')
            || matches!(
                ty,
                "str" | "bool" | "int" | "float" | "decimal" | "rational" | "ref"
            )
        {
            return Err(span.error(format!("enum default requires an enum type, got {ty}")));
        }
        if !name.is_empty() && name != ty {
            // A short type always denotes the current package, never an import.
            let package = self.unit.parsed.header["pack"]["id"].as_str();
            // Isolated editor recovery has no manifest; defer the owner check.
            let same = |qualified: &str, short: &str| {
                qualified.rsplit_once('.').is_some_and(|(owner, local)| {
                    package.is_none_or(|p| p == owner) && local == short
                })
            };
            if !same(&name, ty) && !same(ty, &name) {
                return Err(span.error(format!("expected enum {ty}, got {name}")));
            }
        }
        Ok(member.into())
    }

    fn literal(&mut self) -> PResult<Value> {
        match self.text() {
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
        let ty = self.nested_type(0)?;
        self.note(SourceRole::TypeEnd);
        Ok(ty)
    }

    // 容器嵌套共享同一深度上限。只在完整字段类型末尾发 TypeEnd，避免编辑器把键类型
    // 当作整个字段。Map 使用已有字符串键值编码，不把字典误当成一组固定的组件字段。
    fn nested_type(&mut self, depth: usize) -> PResult<String> {
        let mut lists = 0;
        while self.text() == "[" {
            if depth + lists >= MAX_DEPTH {
                return Err(self.here().span.error("source nesting limit exceeded"));
            }
            self.pos += 1;
            lists += 1;
        }
        self.note(SourceRole::Type);
        let mut name = self.name()?;
        if self.text() == "<" && name == "Map" {
            if depth + lists >= 32 {
                return Err(self.here().span.error("map nesting limit exceeded"));
            }
            self.expect("<")?;
            let key = self.here();
            let raw = self.ident()?;
            if self.type_arg(raw).unwrap_or(raw) != "str" {
                return Err(key.span.error("Map keys must have type str"));
            }
            self.expect(",")?;
            let value = self.nested_type(depth + lists + 1)?;
            self.expect(">")?;
            name = format!("map(str,{value})");
        } else if self.text() == "<" {
            name = self.specialization_at(&name, depth + lists, true)?;
        } else if let Some(concrete) = self.type_arg(&name) {
            let arg = concrete.to_owned();
            if self.probing_template {
                self.used_parameters.insert(name);
            } else {
                self.guard_argument_scope(&arg)?;
            }
            name = arg;
        }
        if matches!(name.as_str(), "node" | "edge") {
            name = format!("ref({name})");
        }
        loop {
            if self.eat("?") {
                name = format!("optional({name})");
            }
            if lists == 0 {
                return Ok(name);
            }
            self.expect("]")?;
            name = format!("list({name})");
            lists -= 1;
        }
    }

    fn mark_declaration(&mut self, section: &str, name: &str, span: Span) -> PResult<()> {
        if matches!(section, "views" | "queries") && self.unit.verification_views.contains(name) {
            return Err(span.error(format!("conflict with verification view {name}")));
        }
        // These pairs share a namespace in the compiler, even though they
        // have distinct blueprint paths. Keep legacy checks in the compiler.
        if let Mode::Member(_) = self.mode {
            let other = match section {
                "views" => Some("queries"),
                "queries" => Some("views"),
                "predicates" => Some("natives"),
                "natives" => Some("predicates"),
                _ => None,
            };
            if let Some(other) = other {
                self.check_unique(&format!("{other}.{name}"), span)?;
            }
        }
        self.mark(format!("{section}.{name}"), span)
    }

    fn check_unique(&self, path: &str, span: Span) -> PResult<()> {
        if let Some(first) = self
            .unit
            .parsed
            .locations
            .get(path)
            .or_else(|| self.pending.get(path))
        {
            let files = match self.mode {
                Mode::Standalone => &[][..],
                Mode::Member(files) => files,
            };
            return Err(span.error(format!(
                "duplicate {path} (first at {})",
                first.label(files)
            )));
        }
        Ok(())
    }

    fn mark(&mut self, path: String, span: Span) -> PResult<()> {
        self.check_unique(&path, span)?;
        self.pending.insert(path, span);
        Ok(())
    }
}
