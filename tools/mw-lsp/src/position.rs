//! The frontend uses half-open UTF-8 byte spans. Never use its display column
//! as an LSP character offset (an emoji takes two UTF-16 code units).
use serde_json::{json, Value};

pub fn offset(text: &str, pos: &Value) -> Option<usize> {
    let line = usize::try_from(pos["line"].as_u64()?).ok()?;
    let character = usize::try_from(pos["character"].as_u64()?).ok()?;
    let start = if line == 0 {
        0
    } else {
        text.match_indices('\n').nth(line - 1)?.0 + 1
    };
    let rest = &text[start..];
    let end = rest.find(['\r', '\n']).unwrap_or(rest.len());
    let mut units = 0;
    for (index, c) in rest[..end].char_indices() {
        if units == character {
            return Some(start + index);
        }
        units += c.len_utf16();
        if units > character {
            return None; // inside a surrogate pair
        }
    }
    // Positions past the end of a line denote its end (LSP 3.17).
    Some(start + end)
}

// An outline can contain thousands of locations. Index once rather than
// rescanning the prefix of a large file for each start and end position.
pub struct Lines<'a> {
    text: &'a str,
    starts: Vec<usize>,
}

impl<'a> Lines<'a> {
    pub fn new(text: &'a str) -> Self {
        let mut starts = vec![0];
        starts.extend(text.match_indices('\n').map(|(byte, _)| byte + 1));
        Self { text, starts }
    }

    fn position(&self, byte: usize) -> Value {
        let mut byte = byte.min(self.text.len());
        while !self.text.is_char_boundary(byte) {
            byte -= 1;
        }
        let line = self.starts.partition_point(|&s| s <= byte) - 1;
        let tail = &self.text[self.starts[line]..byte];
        let character = tail.trim_end_matches('\r').encode_utf16().count();
        json!({"line":line, "character":character})
    }

    pub fn range(&self, start: usize, end: usize) -> Value {
        json!({"start":self.position(start), "end":self.position(end.max(start))})
    }
}

pub fn range(text: &str, start: usize, end: usize) -> Value {
    Lines::new(text).range(start, end)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn crlf_utf16_and_eof() {
        let text = "中🙂文\r\n⚡\n";
        for i in [0, 3, 7, 10, 12, 15, 16] {
            assert_eq!(offset(text, &Lines::new(text).position(i)), Some(i));
        }
        assert_eq!(offset(text, &json!({"line":0,"character":2})), None);
        assert_eq!(offset(text, &json!({"line":0,"character":100})), Some(10));
        assert_eq!(offset(text, &json!({"line":3,"character":0})), None);
        assert_eq!(
            range(text, 7, 12),
            json!({"start":{"line":0,"character":3}, "end":{"line":1,"character":0}})
        );
    }
}
