use jieba_rs::Jieba;
use meanwhile_blueprint::AnalyzerKind::{self, CjkNgram, FuzzyTrigram, TokenBm25};
use std::sync::LazyLock;
use tantivy::tokenizer::{Token, MAX_TOKEN_LEN};

pub(crate) const ALL: &[AnalyzerKind] = &[CjkNgram, TokenBm25, FuzzyTrigram];
static JIEBA: LazyLock<Jieba> = LazyLock::new(Jieba::new);

fn cjk(c: char) -> bool {
    matches!(c as u32,
        0x3400..=0x4dbf | 0x4e00..=0x9fff | 0xf900..=0xfaff | 0x20000..=0x323af |
        0x3040..=0x30ff | 0x31f0..=0x31ff | 0xff66..=0xff9f |
        0x1100..=0x11ff | 0x3130..=0x318f | 0xac00..=0xd7a3)
}

// Namespaces keep literal terms, CJK fallback evidence and typo matches distinct.
pub(crate) fn tokens(text: &str, kinds: &[AnalyzerKind]) -> Vec<Token> {
    let mut out = Vec::new();
    let mut emit = |from, to, term: String| {
        if term.len() <= MAX_TOKEN_LEN {
            out.push(Token {
                offset_from: from,
                offset_to: to,
                position: out.len(),
                position_length: 1,
                text: term,
            });
        }
    };
    let mut chars = text.char_indices().peekable();
    while let Some((start, ch)) = chars.next() {
        if cjk(ch) && ch.is_alphanumeric() {
            while chars
                .next_if(|&(_, c)| cjk(c) && c.is_alphanumeric())
                .is_some()
            {}
            if !kinds.contains(&CjkNgram) {
                continue;
            }
            let end = chars.peek().map_or(text.len(), |&(i, _)| i);
            let run = &text[start..end];
            for t in JIEBA.cut_for_search(run, true) {
                emit(
                    start + t.byte_start,
                    start + t.byte_end,
                    format!("j:{}", t.word),
                );
            }
            let mut last = None;
            for (i, c) in run.char_indices() {
                let from = start + i;
                let to = from + c.len_utf8();
                if let Some(p) = last {
                    emit(p, to, format!("b:{}", &text[p..to]));
                }
                emit(from, to, format!("c:{c}"));
                last = Some(from);
            }
        } else if ch.is_alphanumeric() || ch == '/' {
            while chars
                .next_if(|&(_, c)| (!cjk(c) && c.is_alphanumeric()) || "_-/".contains(c))
                .is_some()
            {}
            let end = chars.peek().map_or(text.len(), |&(i, _)| i);
            let ident = &text[start..end];
            if !ident.chars().any(char::is_alphanumeric) {
                continue;
            }
            let exact = kinds.contains(&TokenBm25);
            if exact {
                emit(start, end, format!("w:{}", ident.to_lowercase()));
            }
            // Also match individual path, snake_case, ticket and camelCase parts.
            let mut part = start;
            let mut lower = false;
            for (i, c) in ident.char_indices().chain([(ident.len(), ' ')]) {
                let at = start + i;
                if !c.is_alphanumeric() || (lower && c.is_uppercase()) {
                    if part < at {
                        let word = text[part..at].to_lowercase();
                        if exact && (part != start || at != end) {
                            emit(part, at, format!("w:{word}"));
                        }
                        if kinds.contains(&FuzzyTrigram) {
                            let mut letters = word.chars();
                            if let (Some(a), Some(b)) = (letters.next(), letters.next()) {
                                let (mut x, mut y) = ('^', a);
                                for z in [b].into_iter().chain(letters).chain(['$']) {
                                    emit(part, at, format!("t:{x}{y}{z}"));
                                    (x, y) = (y, z);
                                }
                            }
                        }
                    }
                    part = if c.is_alphanumeric() {
                        at
                    } else {
                        at + c.len_utf8()
                    };
                }
                lower = c.is_lowercase();
            }
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn jieba_search_terms_and_fallbacks_respect_boundaries() {
        let text = "中华人民共和国，老单 日本語 한글 𠀀";
        let terms = tokens(text, &[CjkNgram]);
        for term in [
            "j:中华人民共和国",
            "j:共和国",
            "b:老单",
            "c:单",
            "b:本語",
            "b:한글",
            "c:𠀀",
        ] {
            assert!(terms.iter().any(|t| t.text == term), "{term}");
        }
        for t in terms {
            assert_eq!(&t.text[2..], &text[t.offset_from..t.offset_to]);
            assert_ne!(t.text, "b:单日");
            assert_ne!(t.text, "b:国老");
        }
    }
}
