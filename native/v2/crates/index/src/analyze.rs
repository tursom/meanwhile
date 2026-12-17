use std::collections::BTreeMap;

pub(crate) const LENGTH: &str = "dl";

fn cjk(c: char) -> bool {
    matches!(c as u32,
        0x3400..=0x4dbf | 0x4e00..=0x9fff | 0xf900..=0xfaff | 0x20000..=0x323af |
        0x3040..=0x30ff | 0x31f0..=0x31ff | 0xff66..=0xff9f |
        0x1100..=0x11ff | 0x3130..=0x318f | 0xac00..=0xd7a3)
}

fn emit(terms: &mut BTreeMap<String, u32>, term: String) {
    let freq = terms.entry(term).or_default();
    *freq = freq.saturating_add(1);
}

fn flush_word(terms: &mut BTreeMap<String, u32>, word: &mut String) {
    if word.is_empty() {
        return;
    }
    emit(terms, format!("w:{word}"));
    // One boundary marker at each end keeps short words searchable and
    // preserves a shared prefix/suffix through an internal spelling error.
    let mut chars = word.chars();
    if let (Some(mut a), Some(mut b)) = (chars.next(), chars.next()) {
        emit(terms, format!("t:^{a}{b}"));
        for c in chars.chain(['$']) {
            emit(terms, format!("t:{a}{b}{c}"));
            (a, b) = (b, c);
        }
    }
    word.clear();
}

/// Analyze one complete document. Persist **all** entries verbatim as
/// `(term, entity, freq)` and replace the previous set on changes. `dl` is the
/// logical length (one per word or CJK character), independent of overlapping
/// grams. Its posting list supplies the visible corpus size and total length.
/// Empty documents have no postings. Keys are opaque to the storage layer.
pub fn postings(text: &str) -> BTreeMap<String, u32> {
    let mut terms = BTreeMap::new();
    let mut length = 0u32;
    let mut word = String::new();
    let mut previous = None;
    for c in text.chars() {
        if c.is_alphanumeric() && !cjk(c) {
            previous = None;
            if word.is_empty() {
                length = length.saturating_add(1);
            }
            word.extend(c.to_lowercase());
        } else {
            flush_word(&mut terms, &mut word);
            if cjk(c) && c.is_alphanumeric() {
                length = length.saturating_add(1);
                emit(&mut terms, format!("c:{c}"));
                if let Some(a) = previous {
                    emit(&mut terms, format!("b:{a}{c}"));
                }
                previous = Some(c);
            } else {
                previous = None;
            }
        }
    }
    flush_word(&mut terms, &mut word);
    if length != 0 {
        terms.insert(LENGTH.to_owned(), length);
    }
    terms
}
