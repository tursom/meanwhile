//! D24: reuse a trusted observation prefix only in a local append candidate.
use super::*;
use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;

pub(crate) type Tails = BTreeMap<String, Tail>;

pub(crate) struct Tail {
    pub(super) page: u64,
    previous: Bounds,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Bounds {
    count: u64,
    latest: (u64, u64, u64),
    base: u64,
    stability: u64,
    last_strengthened: u64,
    turn: u64,
    cues: BTreeSet<(String, u64)>,
}

pub(crate) fn plan(tails: &mut Tails, rows: &Value, root: &str, next: u64) -> Result<bool> {
    let count = next % WIDTH;
    if count == 0 {
        return Ok(false);
    }
    let page = next / WIDTH;
    let dir = &rows[format!("{root}recall/1")];
    let pages = &dir["observations/rows"];
    if (!dir.is_null() && !dir.is_object()) || (!pages.is_null() && !pages.is_object()) {
        return Err(INVALID);
    }
    let raw = &pages[page.to_string()];
    let Ok(previous) = serde_json::from_value::<Bounds>(raw.clone()) else {
        return Ok(false);
    };
    if previous.count != count
        || previous.stability == 0
        || previous.turn != 0
        || !(next - count..next).contains(&previous.latest.2)
        || serde_json::to_value(&previous)? != *raw
    {
        return Ok(false);
    }
    let scope = root.strip_suffix('/').ok_or(INVALID)?;
    tails.insert(scope.to_owned(), Tail { page, previous });
    Ok(true)
}

impl Tail {
    pub(super) fn append(&self, rows: &Map<String, Value>, prefix: &str) -> Result<Value> {
        let old = &self.previous;
        let counter = prefix.strip_suffix("rows").ok_or(INVALID)?.to_owned() + "next";
        let end = rows.get(&counter).and_then(Value::as_u64).ok_or(INVALID)?;
        let size = end
            .checked_sub(self.page * WIDTH)
            .ok_or(INVALID)?
            .min(WIDTH);
        let mut delta: Bounds =
            serde_json::from_value(summarize_from(rows, prefix, self.page, old.count)?)?;
        if delta.count == 0 || delta.count + old.count != size {
            return Err(INVALID);
        }
        delta.count = size;
        delta.latest = delta.latest.max(old.latest);
        delta.base = delta.base.max(old.base);
        delta.stability = delta.stability.max(old.stability);
        delta.last_strengthened = delta.last_strengthened.max(old.last_strengthened);
        delta.cues.extend(old.cues.iter().cloned());
        Ok(serde_json::to_value(delta)?)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    const ROOT: &str = "@scope/actors/listener/1/";
    const DIR: &str = "@scope/actors/listener/1/recall/1";

    fn row(seq: u64) -> Value {
        json!({"seq":seq,"turn":seq+1,"minute":0,"base":80,"stability":8,"last_strengthened":0})
    }

    fn prefix() -> Result<Value> {
        let mut rows = json!({});
        rows[MANIFEST] = FORMAT.into();
        rows[format!("{ROOT}observations/next")] = 2.into();
        for i in 0..2 {
            rows[format!("{ROOT}observations/rows/{i:020}")] = row(i);
        }
        let old = &mut rows[format!("{ROOT}observations/rows/{:020}", 0)];
        old["base"] = 100.into();
        old["cues"] = json!({"topic/1":[5]});
        refresh(&Value::Null, &mut rows)?;
        Ok(rows)
    }

    fn append(before: &Value, tails: Tails) -> Result<Value> {
        let mut rows = before.clone();
        rows[format!("{ROOT}observations/rows/{:020}", 2)] = row(2);
        rows[format!("{ROOT}observations/next")] = 3.into();
        refresh_dirty(before, &mut rows, tails)?;
        Ok(rows[DIR].clone())
    }

    #[test]
    fn absent_or_invalid_summary_requires_old_rows() -> Result<()> {
        let rows = prefix()?;
        let expected = append(&rows, Tails::new())?;
        let valid = &rows[DIR]["observations/rows"]["0"];
        for (key, value) in [
            ("count", json!(0)),
            ("stability", json!(0)),
            ("turn", json!(1)),
            ("latest", json!([1, 1, 9])),
            ("base", json!(false)),
            ("extra", json!(1)),
            ("cues", json!([["topic/1", 5], ["topic/1", 5]])),
            ("missing", Value::Null),
        ] {
            let mut bad = rows.clone();
            let pages = &mut bad[DIR]["observations/rows"];
            if key == "missing" {
                pages.as_object_mut().unwrap().remove("0");
            } else {
                pages["0"][key] = value;
            }
            assert_ne!(pages["0"], *valid);
            let mut tails = Tails::new();
            assert!(!plan(&mut tails, &bad, ROOT, 2)?);
            assert_eq!(append(&bad, tails)?, expected);
        }
        Ok(())
    }

    #[test]
    fn correction_cannot_use_a_monotone_merge() -> Result<()> {
        let before = prefix()?;
        let mut corrected = before.clone();
        corrected[format!("{ROOT}observations/rows/{:020}", 0)] = row(0);
        refresh(&before, &mut corrected)?;
        let page = &corrected[DIR]["observations/rows"]["0"];
        assert_eq!(page["base"], 80);
        assert_eq!(page["cues"], json!([]));
        Ok(())
    }

    #[test]
    fn structurally_valid_stale_summary_is_not_a_proof_of_its_prefix() -> Result<()> {
        let mut stale = prefix()?;
        stale[DIR]["observations/rows"]["0"]["cues"] = json!([]);
        let mut tails = Tails::new();
        assert!(plan(&mut tails, &stale, ROOT, 2)?);
        let rebuilt = append(&stale, Tails::new())?;
        let merged = append(&stale, tails)?;
        assert_ne!(merged, rebuilt);
        assert_eq!(
            rebuilt["observations/rows"]["0"]["cues"],
            json!([["topic/1", 5]])
        );
        Ok(())
    }
}
