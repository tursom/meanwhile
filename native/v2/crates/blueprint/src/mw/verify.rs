//! Authoring-only verification models. Never export the document returned here.
use super::{lexer, lower, parser, Diagnostic, Document, Span};
use meanwhile_model::Value;
use std::collections::BTreeMap;

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Model {
    pub name: String,
    pub span: Span,
    pub domains: BTreeMap<String, Domain>,
    pub actions: Vec<Explore>,
    pub properties: Vec<Property>,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Domain {
    Nodes(String),
    Fresh(Vec<String>),
    Values(Vec<Value>),
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Explore {
    pub action: String,
    pub span: Span,
    pub args: BTreeMap<String, String>,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Expectation {
    Invariant,
    Cover,
    Empty,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Property {
    pub name: String,
    pub span: Span,
    pub expect: Expectation,
    pub bindings: BTreeMap<String, String>,
    /// Private boolean filter or a user-supplied diagnostic view for `expect empty`.
    pub view: String,
}

/// Parse a standalone source, including private property views for verification only.
pub fn parse(source: &str) -> Result<(Document, Vec<Model>), Diagnostic> {
    let tokens = lexer::significant(source)?;
    let mut models = Vec::new();
    let parsed = parser::standalone(&tokens, Some(&mut models))?;
    Ok((lower::lower(parsed, &[])?, models))
}

pub fn parse_package(
    header: &crate::package::Header,
    files: &[(&str, &str)],
) -> Result<(Document, Vec<Model>), Diagnostic> {
    let mut models = Vec::new();
    let doc = super::package_document(header, files, Some(&mut models))?;
    Ok((doc, models))
}
