use super::{Diagnostic, Span};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum TokenKind {
    Whitespace,
    Comment,
    Identifier,
    Integer,
    Float,
    String,
    Punctuation,
    Eof,
}

#[derive(Clone, Copy, Debug)]
pub struct Token<'a> {
    pub text: &'a str,
    pub span: Span,
    pub kind: TokenKind,
}

/// Lossless token stream, including trivia and the zero-width end marker.
pub fn lex(source: &str) -> Result<Vec<Token<'_>>, Diagnostic> {
    scan(source, true, 0)
}

pub(super) fn significant(source: &str) -> Result<Vec<Token<'_>>, Diagnostic> {
    scan(source, false, 0)
}

pub(super) fn scan(source: &str, trivia: bool, file: usize) -> Result<Vec<Token<'_>>, Diagnostic> {
    const LIMIT: usize = 1 << 20;
    let mut cursor = Span {
        file,
        ..Span::START
    };
    if source.len() > LIMIT && source.chars().count() > LIMIT {
        return Err(cursor.error("source exceeds 1 Mi characters"));
    }
    let mut tokens = Vec::new();
    let mut count = 0;
    let mut depth = 0usize;
    while cursor.start < source.len() {
        let rest = &source[cursor.start..];
        let ch = rest.chars().next().unwrap();
        let mut span = Span {
            end: cursor.start + ch.len_utf8(),
            ..cursor
        };
        let (kind, len) = match ch {
            '/' if rest.starts_with("//") => {
                (TokenKind::Comment, rest.find('\n').unwrap_or(rest.len()))
            }
            c if c.is_whitespace() => (TokenKind::Whitespace, rest.len() - rest.trim_start().len()),
            c if crate::identifier_start(c) => (
                TokenKind::Identifier,
                rest.chars()
                    .take_while(|&c| crate::identifier_continue(c))
                    .map(char::len_utf8)
                    .sum(),
            ),
            '0'..='9' => {
                let n = number_len(rest);
                let kind = if rest[..n].contains(['.', 'e', 'E']) {
                    TokenKind::Float
                } else {
                    TokenKind::Integer
                };
                (kind, n)
            }
            '"' | '\'' => (
                TokenKind::String,
                quoted(rest, ch as u8)
                    .ok_or_else(|| span.error("invalid or unterminated string"))?,
            ),
            _ if rest.starts_with("<->") || rest.starts_with("]->") => (TokenKind::Punctuation, 3),
            _ if matches!(
                rest.as_bytes().get(..2),
                Some(b"::" | b"->" | b"<-" | b"==" | b"!=" | b"<=" | b">=" | b"=>" | b"-[")
            ) =>
            {
                (TokenKind::Punctuation, 2)
            }
            c if ".{}()[],:@?=+*/%<>-|".contains(c) => (TokenKind::Punctuation, 1),
            _ => return Err(span.error(format!("unexpected character {ch:?}"))),
        };
        span.end = span.start + len;
        let text = &rest[..len];
        let significant = !matches!(kind, TokenKind::Comment | TokenKind::Whitespace);
        if significant {
            count += 1;
            if count > 100_000 {
                return Err(span.error("too many tokens"));
            }
            match text {
                "(" | "{" | "[" | "-[" => depth += 1,
                ")" | "}" | "]" | "]->" => depth = depth.saturating_sub(1),
                _ => {}
            }
            if depth > 96 {
                return Err(span.error("source nesting limit exceeded"));
            }
        }
        if trivia || significant {
            tokens.push(Token { text, span, kind });
        }
        cursor.start = span.end;
        cursor.end = span.end;
        for c in text.chars() {
            if c == '\n' {
                cursor.line += 1;
                cursor.col = 1;
            } else {
                cursor.col += 1;
            }
        }
    }
    tokens.push(Token {
        text: "",
        span: cursor,
        kind: TokenKind::Eof,
    });
    Ok(tokens)
}

/// Shared with the scalar compiler. Input starts with a decimal digit. Each
/// optional suffix must contain digits; leave malformed suffixes for diagnostics.
pub fn number_len(source: &str) -> usize {
    let bytes = source.as_bytes();
    let digits = |at: usize| {
        bytes[at..]
            .iter()
            .take_while(|b| b.is_ascii_digit())
            .count()
    };
    let mut n = digits(0);
    if bytes.get(n) == Some(&b'.') && bytes.get(n + 1).is_some_and(u8::is_ascii_digit) {
        n += 1 + digits(n + 1);
    }
    if matches!(bytes.get(n), Some(b'e' | b'E')) {
        let start = n + 1 + usize::from(matches!(bytes.get(n + 1), Some(b'+' | b'-')));
        if bytes.get(start).is_some_and(u8::is_ascii_digit) {
            n = start + digits(start);
        }
    }
    n
}

fn quoted(source: &str, quote: u8) -> Option<usize> {
    let mut bytes = source.bytes().enumerate().skip(1);
    while let Some((i, b)) = bytes.next() {
        match b {
            b if b == quote => return Some(i + 1),
            b'\n' | b'\r' => return None,
            b'\\' => {
                let (_, escaped) = bytes.next()?;
                if escaped != quote && !matches!(escaped, b'\\' | b'n' | b'r' | b't') {
                    return None;
                }
            }
            _ => {}
        }
    }
    None
}
