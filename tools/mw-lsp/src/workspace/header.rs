use super::Key;
use meanwhile_blueprint::mw::{self, Document, Span, Token, TokenKind};
use serde_json::Value;

pub(super) struct Header {
    pub key: Key,
    pub imports: Vec<(Key, Span)>,
}

impl Header {
    pub fn from_document(doc: &Document) -> Option<Self> {
        fn key(value: &Value) -> Option<Key> {
            Some((value["id"].as_str()?.into(), value["version"].as_u64()?))
        }
        let package = key(&doc.doc["pack"])?;
        let file = doc.locate("");
        let imports = doc.doc["requires"]
            .as_array()
            .into_iter()
            .flatten()
            .enumerate()
            .filter_map(|(i, dep)| {
                // These are already local paths, not qualified compiler rules.
                // YAML/JSON have no location table, only a file-level fallback.
                let span = doc
                    .locations
                    .get(&format!("requires.{i}"))
                    .copied()
                    .unwrap_or(file);
                Some((key(dep)?, span))
            })
            .collect();
        Some(Self {
            key: package,
            imports,
        })
    }

    pub fn read(text: &str, format: &str) -> Option<Self> {
        if format != "mw" {
            return Self::from_document(&Document::from_source(text, format).ok()?);
        }
        // A broken string in a body must not hide imports or expose tokens in
        // the string. The lexer reports the first bad token's starting byte.
        let tokens = mw::lex(text)
            .or_else(|error| mw::lex(&text[..error.span.start]))
            .ok()?;
        let mut tokens = tokens
            .into_iter()
            .filter(|t| !matches!(t.kind, TokenKind::Whitespace | TokenKind::Comment));
        let (key, _) = reference(&mut tokens, "pack")?;
        let imports = std::iter::from_fn(|| reference(&mut tokens, "use")).collect();
        Some(Self { key, imports })
    }
}

// Only the contiguous, complete header prefix is an editing fact. Never use
// these tokens to construct a Document or accept a strict check.
fn reference<'a>(
    tokens: &mut impl Iterator<Item = Token<'a>>,
    keyword: &str,
) -> Option<(Key, Span)> {
    if tokens.next()?.text != keyword {
        return None;
    }
    let mut id = String::new();
    let mut part = tokens.next()?;
    let mut span = part.span;
    loop {
        if part.kind != TokenKind::Identifier || !part.text.is_ascii() || part.text.len() > 128 {
            return None;
        }
        id.push_str(part.text);
        match tokens.next()?.text {
            "." => id.push('.'),
            "@" => break,
            _ => return None,
        }
        part = tokens.next()?;
    }
    let version = tokens.next()?;
    if version.kind != TokenKind::Integer || version.text.len() > 20 {
        return None;
    }
    span.end = version.span.end;
    Some(((id, version.text.parse::<u32>().ok()?.into()), span))
}
