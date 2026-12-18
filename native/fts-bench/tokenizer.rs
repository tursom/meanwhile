use jieba_rs::Jieba;
use tantivy::tokenizer::{TextAnalyzer, Token, TokenStream};

#[derive(Debug, Clone, Copy)]
pub enum Mode {
    Default,
    Bigram,
    UniBi,
    Precise,
    Search,
    Hybrid,
}

impl Mode {
    pub const ALL: [Self; 6] = [
        Self::Default,
        Self::Bigram,
        Self::UniBi,
        Self::Precise,
        Self::Search,
        Self::Hybrid,
    ];

    pub fn tokens(self, text: &str, jieba: &Jieba, default: &mut TextAnalyzer) -> Vec<Token> {
        let mut tokens = vec![];
        if matches!(self, Self::Default) {
            default
                .token_stream(text)
                .process(&mut |t| tokens.push(t.clone()));
            return tokens;
        }
        let mut emit = |from: usize, to: usize| {
            tokens.push(Token {
                offset_from: from,
                offset_to: to,
                position: tokens.len(),
                position_length: 1,
                text: text[from..to].to_ascii_lowercase(),
            })
        };
        let mut it = text.char_indices().peekable();
        while let Some((start, c)) = it.next() {
            if c.is_ascii_alphanumeric() || c == '/' {
                while it
                    .next_if(|&(_, ch)| ch.is_ascii_alphanumeric() || "_-/".contains(ch))
                    .is_some()
                {}
                let end = it.peek().map_or(text.len(), |&(i, _)| i);
                let ident = &text[start..end];
                if ident != "/" {
                    emit(start, end);
                }
                // Preserve paths and IDs verbatim as well as their components.
                let mut part = start;
                for (i, ch) in ident.char_indices() {
                    let i = start + i;
                    if !ch.is_ascii_alphanumeric() {
                        if i > part {
                            emit(part, i);
                        }
                        part = i + 1;
                    } else if i > part
                        && ch.is_ascii_uppercase()
                        && text.as_bytes()[i - 1].is_ascii_lowercase()
                    {
                        emit(part, i);
                        part = i;
                    }
                }
                if part > start && part < end {
                    emit(part, end);
                }
            } else if c.is_alphabetic() {
                while it
                    .next_if(|&(_, ch)| !ch.is_ascii() && ch.is_alphabetic())
                    .is_some()
                {}
                let end = it.peek().map_or(text.len(), |&(i, _)| i);
                let run = &text[start..end];
                let mut spans = vec![];
                let words = match self {
                    Self::Precise => jieba.cut(run, true),
                    Self::Search | Self::Hybrid => jieba.cut_for_search(run, true),
                    _ => vec![],
                };
                spans.extend(words.iter().map(|w| (w.byte_start, w.byte_end)));
                if matches!(self, Self::Bigram | Self::UniBi | Self::Hybrid) {
                    let mut prev = None;
                    for (i, ch) in run.char_indices() {
                        let j = i + ch.len_utf8();
                        if let Some(p) = prev {
                            spans.push((p, j));
                        }
                        if matches!(self, Self::UniBi) || ch.len_utf8() == run.len() {
                            spans.push((i, j));
                        }
                        prev = Some(i);
                    }
                }
                spans.sort_unstable();
                spans.dedup();
                for (i, j) in spans {
                    emit(start + i, start + j);
                }
            }
        }
        tokens
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use tantivy::tokenizer::TokenizerManager;

    #[test]
    fn terms_preserve_source_offsets_and_identifier_parts() {
        let jieba = Jieba::new();
        let mut default = TokenizerManager::default().get("default").unwrap();
        let text = "蓝图，升级 BUG-1234 /api/v2/orders/refund OrderService refund_days";
        for mode in Mode::ALL {
            let tokens = mode.tokens(text, &jieba, &mut default);
            for t in &tokens {
                assert_eq!(
                    t.text,
                    text[t.offset_from..t.offset_to].to_ascii_lowercase()
                );
                assert_ne!(t.text, "图升");
            }
            if !matches!(mode, Mode::Default) {
                for term in [
                    "bug-1234",
                    "1234",
                    "/api/v2/orders/refund",
                    "orders",
                    "orderservice",
                    "service",
                    "refund_days",
                    "days",
                ] {
                    assert!(tokens.iter().any(|t| t.text == term), "{mode:?}: {term}");
                }
            }
        }
        let tokens = Mode::Hybrid.tokens("退款退款", &jieba, &mut default);
        assert_eq!(tokens.iter().filter(|t| t.text == "退款").count(), 2);
    }
}
