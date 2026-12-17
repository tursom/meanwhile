//! A closed private working set for ordinary, append-only action deliveries.
//! Only Native selects keys; the host cannot supply a patch or a read set.
use super::{actor, number, Journal, Source};
use crate::{blocks, recall, settlement::MANIFEST, storage::Records, Error, Result};
use serde_json::{json, Value};
use std::collections::BTreeSet;

pub(crate) const UNBOUND: &str = "@scope/unbound/1";

pub(crate) fn mark_unbound(private: &mut Value) -> Result<()> {
    if !recall::indexed(&private[MANIFEST]) {
        return Ok(());
    }
    let rows = private.as_object_mut().ok_or(Error::Missing)?;
    if rows.contains_key(UNBOUND) {
        return Err(Error::Invalid("unexpected host marker"));
    }
    // Settlement forbids introducing a program into an unbound world.
    if !rows.keys().any(|k| k.starts_with("scope/program/")) {
        rows.insert(UNBOUND.into(), true.into());
    }
    Ok(())
}

pub(crate) fn local_header(tx: &dyn Records, cid: &str, state: &Value) -> Result<Option<Value>> {
    let keys = [
        MANIFEST,
        super::layers::POLICY,
        UNBOUND,
        "$serial",
        "$simulation",
        crate::settlement::COGNITION,
        "@engine/bindings/index",
        super::domains::CATALOG,
        "scope/program/meta",
    ]
    .map(String::from);
    let rows = blocks::read_keys(tx, cid, &keys)?;
    if !recall::indexed(&rows[MANIFEST])
        || rows[UNBOUND] != true
        || rows.get("scope/program/meta").is_some()
        || rows.get("@engine/bindings/index").is_some()
        || rows.get(super::domains::CATALOG).is_some()
        || rows.get("$simulation").is_some()
        || state["rewrites"]["projections"]
            .as_object()
            .is_none_or(|p| p.values().any(|v| v.get("causal").is_some()))
    {
        return Ok(None);
    }
    Ok(Some(rows))
}

fn load(tx: &dyn Records, cid: &str, rows: &mut Value, keys: Vec<String>) -> Result<()> {
    for part in keys.chunks(256) {
        let Value::Object(batch) = blocks::read_keys(tx, cid, part)? else {
            return Err(Error::Missing);
        };
        rows.as_object_mut().ok_or(Error::Missing)?.extend(batch);
    }
    Ok(())
}

impl Journal {
    pub(crate) fn working_set(
        &self,
        tx: &dyn Records,
        cid: &str,
        before: &Value,
        after: &Value,
        save_id: &str,
        node: u64,
    ) -> Result<Value> {
        let full = || blocks::read(tx, cid, &[]);
        if before["graph"]["events"] != after["graph"]["events"]
            || before["pending"] != after["pending"]
            || self.visual_version != Some(3)
            || self
                .deliveries
                .iter()
                .any(|d| matches!(d.source, Source::Event(_)))
        {
            return full();
        }
        let roots = self
            .deliveries
            .iter()
            .flat_map(|d| d.audience.keys())
            .map(|who| actor(after, who))
            .collect::<Result<BTreeSet<_>>>()?;
        let mut keys = vec![
            MANIFEST.into(),
            "$serial".into(),
            super::layers::POLICY.into(),
        ];
        for root in &roots {
            for suffix in [
                "observations/next",
                "cues/1/next",
                "recognition/visual/1",
                "recognition/item/1",
                "recognition/topic/1",
                "recognition/place/1",
                "recall/1",
                "retained/1",
            ] {
                keys.push(format!("{root}{suffix}"));
            }
        }
        let mut rows = json!({});
        load(tx, cid, &mut rows, keys)?;
        let mut tail = Vec::new();
        for root in &roots {
            let next = rows
                .get(format!("{root}observations/next"))
                .map(number)
                .transpose()?
                .unwrap_or(0);
            if next > 0 && rows[format!("{root}cues/1/next")] != next {
                return full(); // Rebuilding a posting needs the entire stream.
            }
            for seq in next - next % recall::WIDTH..next {
                tail.push(format!("{root}observations/rows/{seq:020}"));
            }
        }
        // The same journal derives proxy-dependent postings and collision keys.
        // A pre-existing ingress could redirect the read set to an older row.
        let mut probe = rows.clone();
        self.clone()
            .apply(before, after, &mut probe, save_id, node)?;
        tail.extend(
            probe
                .as_object()
                .ok_or(Error::Missing)?
                .keys()
                .filter(|k| rows.get(k).is_none())
                .cloned(),
        );
        load(tx, cid, &mut rows, tail)?;
        if rows
            .as_object()
            .ok_or(Error::Missing)?
            .keys()
            .any(|k| k.starts_with("@scope/ingress/"))
        {
            return full();
        }
        Ok(rows)
    }
}
