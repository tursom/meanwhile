//! Derived recall bounds for opted-in stories. Recompute touched pages from the
//! final candidate, including in-place rehearsal and manual episode corrections.
use crate::{settlement::MANIFEST, Error, Result};
use serde_json::{json, Map, Value};
use std::collections::BTreeSet;

mod visibility;

pub(crate) const FORMAT: &str = "meanwhile.scopes/4";
pub(crate) fn indexed(value: &Value) -> bool {
    value == FORMAT || crate::journal::layers::enabled(value)
}
pub(crate) const WIDTH: u64 = 64;
const INVALID: Error = Error::Invalid("invalid recall page");

fn location(key: &str) -> Option<(&str, &'static str, u64)> {
    let (prefix, seq) = key.rsplit_once('/')?;
    let (root, stream) = if let Some(root) = prefix.strip_suffix("/observations/rows") {
        (root, "observations/rows")
    } else {
        (prefix.strip_suffix("/episodes")?, "episodes")
    };
    Some((root, stream, seq.parse::<u64>().ok()? / WIDTH))
}

fn summarize(rows: &Map<String, Value>, prefix: &str, page: u64) -> Result<Value> {
    let mut ids = Vec::new();
    let mut cues = BTreeSet::new();
    let mut latest = (0, 0, 0);
    let (mut base, mut stability, mut anchor) = (0, 0, 0);
    for offset in 0..WIDTH {
        let seq = page * WIDTH + offset;
        let Some(row) = rows.get(&format!("{prefix}/{seq:020}")) else {
            continue;
        };
        let number = |name: &str| row[name].as_u64().ok_or(INVALID);
        if number("seq")? != seq || number("stability")? == 0 {
            return Err(INVALID);
        }
        ids.push(seq);
        latest = latest.max((number("minute")?, number("turn")?, seq));
        base = base.max(number("base")?);
        stability = stability.max(number("stability")?);
        anchor = anchor.max(number("last_strengthened")?);
        if let Some(values) = row.get("cues") {
            for (kind, value) in values.as_object().ok_or(INVALID)? {
                let list = match value {
                    Value::Array(items) => items.as_slice(),
                    _ => std::slice::from_ref(value),
                };
                for id in list {
                    cues.insert((kind, id.as_u64().ok_or(INVALID)?));
                }
            }
        }
    }
    let mut result = json!({"latest":latest, "cues":cues, "base":base,
                            "stability":stability, "last_strengthened":anchor, "turn":0});
    if prefix.ends_with("/episodes") {
        result["ids"] = json!(ids);
    } else {
        if ids.iter().copied().ne((page * WIDTH..).take(ids.len())) {
            return Err(INVALID);
        }
        result["count"] = json!(ids.len());
    }
    Ok(result)
}

pub(crate) fn refresh(before: &Value, after: &mut Value) -> Result<()> {
    visibility::refresh(before, after)?;
    if !indexed(&after[MANIFEST]) {
        return Ok(());
    }
    let rows = after.as_object_mut().ok_or(INVALID)?;
    let mut dirty = BTreeSet::new();
    for (key, value) in rows.iter() {
        if !key.starts_with("@scope/actors/") {
            continue;
        }
        if before.is_null() && key.ends_with("/recall/1") {
            return Err(INVALID);
        }
        if let Some((root, stream, page)) = location(key) {
            if before.get(key) != Some(value) {
                dirty.insert((root.to_owned(), stream, page));
            }
        }
    }
    if let Some(old) = before.as_object() {
        for key in old.keys().filter(|k| k.starts_with("@scope/actors/")) {
            if let Some((root, stream, page)) = location(key) {
                if !rows.contains_key(key) {
                    dirty.insert((root.to_owned(), stream, page));
                }
            }
        }
    }
    for (root, stream, page) in dirty {
        let summary = summarize(rows, &format!("{root}/{stream}"), page)?;
        let dir = rows.entry(format!("{root}/recall/1")).or_insert(json!({}));
        let pages = dir
            .as_object_mut()
            .ok_or(INVALID)?
            .entry(stream)
            .or_insert(json!({}));
        pages[page.to_string()] = summary;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rebuilding_bounds_never_reduces_receiver_state() -> Result<()> {
        let root = "@scope/actors/listener/1";
        let mut private = json!({});
        private[MANIFEST] = crate::journal::layers::FORMAT.into();
        private[format!("{root}/observations/rows/{:020}", 0)] = json!({
            "seq":0, "base":100,"stability":8,"turn":1,"minute":0,"last_strengthened":0
        });
        private[format!("{root}/retained/1")] = json!({"active":{},"days":{"0":{"0":1}}});
        let original = private.clone();
        refresh(&Value::Null, &mut private)?;
        assert!(private
            .as_object_mut()
            .unwrap()
            .remove(&format!("{root}/recall/1"))
            .is_some());
        assert_eq!(private, original);
        Ok(())
    }
}
