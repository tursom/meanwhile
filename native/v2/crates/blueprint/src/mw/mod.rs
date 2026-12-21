//! MW authoring front end. Source metadata is never part of a blueprint or its digest.
mod input;
mod ir;
mod lexer;
mod lower;
#[cfg(test)]
mod package_tests;
mod parser;
mod source;
pub mod verify;

use crate::BlueprintDoc;
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::BTreeMap;
use std::fmt;

// 命名在定义和跨包调用两端都必须可独立计算，不能依赖包的装载顺序。
const GENERIC_PREFIX: &str = "__mw_generic_";

/// 源码和标准文档使用同一套具体实例名；外部传来的应用名必须能由实参重新计算。
pub fn value_symbol(base: &str, args: &[String]) -> Result<String, Diagnostic> {
    let refs = args.iter().map(String::as_str).collect::<Vec<_>>();
    parser::generics::symbol(base, &refs, Span::START)
}

/// 返回单参数容器中叶类型的字节起点、文本；字段绑定与泛型实例化使用同一规则。
pub fn value_leaf(arg: &str) -> (usize, &str) {
    let mut leaf = arg;
    let mut start = 0;
    while let Some(inner) = leaf
        .strip_prefix("optional(")
        .or_else(|| leaf.strip_prefix("list("))
        .or_else(|| leaf.strip_prefix("map(str,"))
        .and_then(|s| s.strip_suffix(')'))
    {
        start += leaf.len() - inner.len() - 1;
        leaf = inner;
    }
    (start, leaf)
}

/// 形参在模板包展开，实参则在原调用包查找。这里只转换叶类型，容器原样保留。
pub fn value_argument(arg: &str, caller: &str, owner: &str) -> String {
    let (start, leaf) = value_leaf(arg);
    if matches!(
        leaf,
        "str"
            | "int"
            | "float"
            | "decimal"
            | "rational"
            | "bool"
            | "node"
            | "edge"
            | "ref"
            | "ref(node)"
            | "ref(edge)"
            | "ref(any)"
    ) {
        return arg.to_owned();
    }
    let (pack, local) = leaf.rsplit_once('.').unwrap_or((caller, leaf));
    let name = if pack == owner {
        local.to_owned()
    } else {
        format!("{pack}.{local}")
    };
    let mut result = arg.to_owned();
    result.replace_range(start..start + leaf.len(), &name);
    result
}

// 从具体实例回到定义包的模板源码。跨包实例在链接时创建，没有前端发出的具体位置。
pub(crate) fn template_path(path: &str) -> Option<String> {
    let path = path
        .strip_prefix("value_types.")?
        .strip_prefix(GENERIC_PREFIX)?;
    let (len, rest) = path.split_once('_')?;
    let (base, suffix) = rest.split_at_checked(len.parse().ok()?)?;
    let end = suffix.find([':', '.']).unwrap_or(suffix.len());
    Some(format!("value_types.{base}{}", &suffix[end..]))
}

// 在调用点报告作者写的实例，避免让用户猜测内部符号的编码。外部文档也可能
// 来自 SDK，不能假定长度或 UTF-8 边界有效。
fn unknown_specialization(name: &str) -> Option<String> {
    let (pack, local) = name.rsplit_once('.').unwrap_or(("", name));
    let (len, rest) = local.strip_prefix(GENERIC_PREFIX)?.split_once('_')?;
    let (base, types) = rest.split_at_checked(len.parse().ok()?)?;
    let types = types.strip_prefix('_')?.replace('_', ", ");
    let prefix = if pack.is_empty() {
        String::new()
    } else {
        format!("{pack}::")
    };
    Some(format!(
        "no specialization {prefix}{base}<{types}>; check type arguments and bounds"
    ))
}

pub use lexer::{lex, number_len, Token, TokenKind};
pub use source::{
    analyze_member, analyze_member_at, analyze_source, SourceAnalysis, SourceItem, SourceRole,
};

fn is_zero(file: &usize) -> bool {
    *file == 0
}

/// Half-open UTF-8 byte range, with a one-based Unicode scalar position for display.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct Span {
    /// 0 for a manifest or a standalone source, otherwise the one-based
    /// index in the package's filename-sorted member list.
    #[serde(default, skip_serializing_if = "is_zero")]
    pub file: usize,
    pub start: usize,
    pub end: usize,
    pub line: usize,
    pub col: usize,
}

impl Span {
    const START: Self = Self {
        file: 0,
        start: 0,
        end: 0,
        line: 1,
        col: 1,
    };

    fn label(self, files: &[(&str, &str)]) -> String {
        let pos = format!("{}:{}", self.line, self.col);
        match self.file.checked_sub(1).and_then(|i| files.get(i)) {
            Some((name, _)) => format!("{name}:{pos}"),
            None => pos,
        }
    }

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
        // A pack named `actions` (or `requires`, etc.) must not hide the
        // corresponding unqualified rules emitted by the compiler.
        let path = rule.replace('[', ".").replace(']', "");
        let local = path.strip_prefix(&format!("{}.", self.id()));
        for mut key in local.into_iter().chain([path.as_str()]) {
            if let Some(span) =
                template_path(key).and_then(|template| self.locations.get(&template))
            {
                return *span;
            }
            while !key.is_empty() {
                if let Some(&span) = self.locations.get(key) {
                    return span;
                }
                key = key.rsplit_once('.').map_or("", |(parent, _)| parent);
            }
        }
        self.locations.get("").copied().unwrap_or(Span::START)
    }

    // Call checking runs before the compiler's DAG pass. Don't blame a call
    // for a missing/wrong direct dependency when no valid signature was available.
    fn manifest_call_error(
        &self,
        package: &str,
        supplied: Option<&Document>,
    ) -> Option<Diagnostic> {
        let (i, required) = self.doc["requires"]
            .as_array()?
            .iter()
            .enumerate()
            .find(|(_, dep)| dep["id"] == package)?;
        let version = required["version"].as_u64()?;
        if supplied.is_some_and(|d| d.doc["pack"]["version"] == version) {
            return None;
        }
        Some(self.locate(&format!("requires.{i}")).error(format!(
            "missing or mismatched dependency {package}/{version}"
        )))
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
            let dep = packs.get(package).copied();
            let fail = |message: String| {
                if call.span.file != 0 {
                    if let Some(error) = doc.manifest_call_error(package, dep) {
                        return (index, error);
                    }
                }
                (index, call.span.error(message))
            };
            if !call.keys.is_empty() {
                return Err(fail(format!("{} expects positional arguments", call.name)));
            }
            if let Some(native) = dep.and_then(|d| d.doc["natives"].get(local)) {
                let arity = native["params"].as_array().map(Vec::len);
                if arity != Some(call.arity) {
                    return Err(fail(format!("wrong arity for {}", call.name)));
                }
                continue;
            }
            let Some(pred) = dep.and_then(|d| d.doc["predicates"].get(local)) else {
                return Err(fail(
                    unknown_specialization(&call.name)
                        .unwrap_or_else(|| format!("unknown function {}", call.name)),
                ));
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
    lower::lower(parser::parse(&tokens)?, &[])
}

/// Compile a validated manifest and (relative filename, source) snapshots.
/// Member IDs and declaration order follow UTF-8 filename order, not read order.
pub fn parse_package(
    header: &crate::package::Header,
    files: &[(&str, &str)],
) -> Result<Document, Diagnostic> {
    package_document(header, files, None)
}

fn package_document(
    header: &crate::package::Header,
    files: &[(&str, &str)],
    models: Option<&mut Vec<verify::Model>>,
) -> Result<Document, Diagnostic> {
    if files.is_empty() {
        return Err(header
            .name_span
            .error("package requires at least one .mw file"));
    }
    let mut files = files.to_vec();
    files.sort_unstable_by_key(|&(name, _)| name);
    if let Some(pair) = files.windows(2).find(|pair| pair[0].0 == pair[1].0) {
        return Err(header
            .name_span
            .error(format!("duplicate member file {}", pair[0].0)));
    }
    lower::lower(parser::package(header, &files, models)?, &files)
}

/// Syntax only; recover at declaration boundaries for unfinished editor buffers.
pub fn syntax_diagnostics(source: &str) -> Vec<Diagnostic> {
    match lexer::significant(source) {
        Ok(tokens) => parser::recover(&tokens, parser::Mode::Standalone),
        Err(error) => vec![error],
    }
}

/// Syntax only for one headerless member. No other sources are consulted.
pub fn syntax_member(source: &str) -> Vec<Diagnostic> {
    match lexer::scan(source, false, 1) {
        Ok(tokens) => parser::recover(&tokens, parser::Mode::Member(&[])),
        Err(error) => vec![error],
    }
}
