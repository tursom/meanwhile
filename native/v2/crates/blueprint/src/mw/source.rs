//! Read-only syntax facts. No lowered document or executable partial tree.
use super::{lexer, parser, Diagnostic, Token, TokenKind};
use std::ops::Range;

pub struct SourceAnalysis<'a> {
    /// Significant tokens including EOF, at the end of the valid prefix.
    pub tokens: Vec<Token<'a>>,
    pub comments: Vec<Token<'a>>,
    pub items: Vec<SourceItem>,
    pub diagnostics: Vec<Diagnostic>,
}

/// A header, import or declaration. Incomplete items are local recovery
/// contexts, never declarations for other files to import.
pub struct SourceItem {
    pub tokens: Range<usize>,
    pub complete: bool,
    /// Production entry points, indexed into `SourceAnalysis::tokens`.
    /// An expected token may be missing (index == tokens.end).
    pub roles: Vec<(usize, SourceRole)>,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum SourceRole {
    Parameter,
    Field,
    FieldEnd,
    Type,
    TypeEnd,
    Owner,
    Component,
    /// A view or query reference (guide entry, lens views, or focus source).
    View,
    Event,
    Index,
    Hook,
    OrderField,
    Body,
    /// Local binding and component block of a node or edge statement.
    Entity,
    EntityBody,
    Statement,
    /// First token after a call/update target, before any value expression.
    TargetEnd,
    LoopBody,
    EdgeFilter,
    NodeFilter,
    Project,
    Primary,
    Arguments,
    ArgumentLabel,
    Record,
    RecordKey,
}

/// Run the ordinary parser with declaration recovery, retaining only source
/// coordinates. Never resume lexing inside an invalid string.
pub fn analyze_source(source: &str) -> SourceAnalysis<'_> {
    analyze(source, 0, parser::Mode::Standalone)
}

/// Analyze a headerless member in isolation, with file ID 1.
pub fn analyze_member(source: &str) -> SourceAnalysis<'_> {
    analyze_member_at(source, 1)
}

/// Retain the caller's package member ID on tokens, comments and diagnostics.
pub fn analyze_member_at(source: &str, file: usize) -> SourceAnalysis<'_> {
    analyze(source, file, parser::Mode::Member(&[]))
}

fn analyze<'a>(source: &'a str, file: usize, mode: parser::Mode<'_>) -> SourceAnalysis<'a> {
    let mut diagnostics = Vec::new();
    let mut tokens = lexer::scan(source, true, file).unwrap_or_else(|error| {
        let prefix = &source[..error.span.start];
        diagnostics.push(error);
        lexer::scan(prefix, true, file).expect("lexer failure is at a token boundary")
    });
    let mut comments = Vec::new();
    tokens.retain(|t| {
        if t.kind == TokenKind::Comment {
            comments.push(*t);
        }
        !matches!(t.kind, TokenKind::Whitespace | TokenKind::Comment)
    });
    let mut items = Vec::new();
    parser::trace(&tokens, mode, Some(&mut items), &mut diagnostics);
    SourceAnalysis {
        tokens,
        comments,
        items,
        diagnostics,
    }
}
