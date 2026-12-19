//! MW authoring front end. Source metadata is never part of a blueprint or its digest.
mod input;
mod ir;
mod lexer;
mod lower;
mod parser;
mod source;

use crate::BlueprintDoc;
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::BTreeMap;
use std::fmt;

pub use lexer::{lex, number_len, Token, TokenKind};
pub use source::{analyze_source, SourceAnalysis, SourceItem, SourceRole};

/// Half-open UTF-8 byte range, with a one-based Unicode scalar position for display.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct Span {
    pub start: usize,
    pub end: usize,
    pub line: usize,
    pub col: usize,
}

impl Span {
    const START: Self = Self {
        start: 0,
        end: 0,
        line: 1,
        col: 1,
    };

    pub fn error(self, message: impl Into<String>) -> Diagnostic {
        Diagnostic {
            span: self,
            message: message.into(),
        }
    }
}

#[derive(Debug, Serialize)]
pub struct Diagnostic {
    pub span: Span,
    pub message: String,
}

impl fmt::Display for Diagnostic {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{}:{}: {}", self.span.line, self.span.col, self.message)
    }
}
impl std::error::Error for Diagnostic {}

impl Diagnostic {
    pub fn from_kernel(docs: &[Document], error: &meanwhile_model::KernelError) -> (usize, Self) {
        let (pack, rule) = error
            .span
            .as_ref()
            .map(|s| (s.pack_id.as_str(), s.rule.as_str()))
            .unwrap_or_default();
        let index = docs
            .iter()
            .position(|d| d.id() == pack)
            .unwrap_or_else(|| docs.len().saturating_sub(1));
        let span = docs
            .get(index)
            .map(|doc| doc.locate(rule))
            .unwrap_or(Span::START);
        let code = serde_json::to_value(error.code).unwrap_or_default();
        (
            index,
            span.error(format!(
                "{} {pack} {rule}: {}",
                code.as_str().unwrap_or("COMPILE_ERROR"),
                error.message
            )),
        )
    }
}

#[derive(Debug, Serialize, Deserialize)]
pub struct ExternalCall {
    pub span: Span,
    pub name: String,
    pub keys: Vec<String>,
    pub arity: usize,
}

/// The side tables survive in the authoring tools only. In particular, validation
/// actions must not be exported, registered as public operations or run in a store.
#[derive(Debug, Serialize, Deserialize)]
pub struct Document {
    pub doc: Value,
    #[serde(default)]
    pub locations: BTreeMap<String, Span>,
    #[serde(default)]
    pub external_calls: Vec<ExternalCall>,
    #[serde(default)]
    pub validation_actions: BTreeMap<String, Value>,
}

impl Document {
    pub fn id(&self) -> &str {
        self.doc["pack"]["id"].as_str().unwrap_or_default()
    }

    pub fn locate(&self, rule: &str) -> Span {
        let mut path = rule
            .strip_prefix(&format!("{}.", self.id()))
            .unwrap_or(rule)
            .replace('[', ".")
            .replace(']', "");
        while !path.is_empty() {
            if let Some(&span) = self.locations.get(&path) {
                return span;
            }
            path.truncate(path.rfind('.').unwrap_or_default());
        }
        self.locations.get("").copied().unwrap_or(Span::START)
    }

    pub fn json(&self) -> String {
        self.doc.to_string()
    }

    pub fn blueprint(&self) -> Result<BlueprintDoc, String> {
        let mut doc: BlueprintDoc =
            serde_json::from_value(self.doc.clone()).map_err(|e| e.to_string())?;
        doc.spans = self
            .locations
            .iter()
            .map(|(path, span)| (path.clone(), (span.line as u32, span.col as u32)))
            .collect();
        Ok(doc)
    }

    /// Return a separate, throwaway document for checking bodies not reached by inlining.
    pub fn validation_blueprint(&self) -> Result<BlueprintDoc, String> {
        let mut doc = self.blueprint()?;
        for (name, action) in &self.validation_actions {
            if doc.actions.contains_key(name) {
                return Err(format!("validation action conflicts with {name}"));
            }
            doc.actions.insert(
                name.clone(),
                serde_json::from_value(action.clone()).map_err(|e| e.to_string())?,
            );
        }
        Ok(doc)
    }
}

// Fixed-width slots preserve source order in the compiler's ordered parameter map.
// The source token limit keeps even the largest signature below 100,000 slots.
fn parameter_slot(index: usize) -> String {
    format!("p{index:05}")
}

/// Verify qualified calls against the positional signatures of their dependencies.
pub fn check_calls(docs: &[Document]) -> Result<(), (usize, Diagnostic)> {
    let packs: BTreeMap<_, _> = docs.iter().map(|d| (d.id(), d)).collect();
    for (index, doc) in docs.iter().enumerate() {
        for call in &doc.external_calls {
            let Some((package, local)) = call.name.rsplit_once('.') else {
                continue;
            };
            let fail = |message: String| (index, call.span.error(message));
            if !call.keys.is_empty() {
                return Err(fail(format!("{} expects positional arguments", call.name)));
            }
            let dep = packs.get(package);
            if let Some(native) = dep.and_then(|d| d.doc["natives"].get(local)) {
                let arity = native["params"].as_array().map(Vec::len);
                if arity != Some(call.arity) {
                    return Err(fail(format!("wrong arity for {}", call.name)));
                }
                continue;
            }
            let Some(pred) = dep.and_then(|d| d.doc["predicates"].get(local)) else {
                return Err(fail(format!("unknown function {}", call.name)));
            };
            let params = pred["params"].as_object();
            let arity = params.map_or(0, serde_json::Map::len);
            if call.arity != arity {
                return Err(fail(format!("{} expects {arity} arguments", call.name)));
            }
            // Zero or one argument has no ordering ambiguity. Never infer a
            // multi-parameter YAML signature from key order or spelling.
            if let Some(params) = params.filter(|_| arity > 1) {
                if arity > 100_000 || !(0..arity).all(|i| params.contains_key(&parameter_slot(i))) {
                    return Err(fail(format!(
                        "{} has no explicit positional parameter order",
                        call.name
                    )));
                }
            }
        }
    }
    Ok(())
}

fn precedence(op: &str) -> u8 {
    match op {
        "or" => 1,
        "and" => 2,
        "==" | "!=" | "<" | "<=" | ">" | ">=" | "has" | "lacks" => 4,
        "+" | "-" => 5,
        "*" | "/" | "%" => 6,
        _ => 0,
    }
}

fn builtin(name: &str) -> bool {
    matches!(
        name,
        "clamp"
            | "abs"
            | "len"
            | "contains"
            | "starts_with"
            | "merge_rank_rrf"
            | "coalesce"
            | "min_non_null"
            | "max_non_null"
            | "decimal"
            | "float"
            | "rational"
    )
}

/// Strict compilation front end. A recovered tree is never used to generate a blueprint.
pub fn parse(source: &str) -> Result<Document, Diagnostic> {
    let tokens = lexer::significant(source)?;
    lower::lower(parser::parse(&tokens)?)
}

/// Syntax only; recover at declaration boundaries for unfinished editor buffers.
pub fn syntax_diagnostics(source: &str) -> Vec<Diagnostic> {
    match lexer::significant(source) {
        Ok(tokens) => parser::recover(&tokens),
        Err(error) => vec![error],
    }
}
