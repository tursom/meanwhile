//! One-pass import of a trusted, frozen export. The checksum detects damage;
//! callers must separately authenticate the source and grant access to the save.
use crate::{
    blocks,
    storage::Records,
    world::{self, Catalog, Node},
    Error, Result,
};
use serde::Deserialize;
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::io::{BufRead, Read};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Snapshot {
    node: u64,
    parent: Option<u64>,
    step: u64,
    state: Value,
    private: Value,
    summary: Value,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Receipt {
    request_id: String,
    digest: String,
    result: Value,
}

fn line(reader: &mut impl BufRead) -> Result<Vec<u8>> {
    let mut data = Vec::new();
    reader.take(128 << 20).read_until(b'\n', &mut data)?;
    if data.last() != Some(&b'\n') {
        return Err(Error::Invalid("missing or oversized transfer line"));
    }
    Ok(data)
}

pub(crate) fn ingest(tx: &mut dyn Records, mut reader: impl BufRead) -> Result<Value> {
    world::fresh(tx)?;
    let raw = line(&mut reader)?;
    let mut digest = Sha256::new();
    digest.update(&raw);
    let mut header: Value = serde_json::from_slice(&raw)?;
    if header["format"] != "meanwhile.transfer/1"
        || header.get("next").is_some()
        || header.get("node_count").is_some()
    {
        return Err(Error::Invalid("transfer header"));
    }
    header.as_object_mut().unwrap().remove("format");
    header["next"] = 0.into();
    header["node_count"] = 0.into();
    let mut catalog: Catalog = serde_json::from_value(header)?;
    world::name(&catalog.save_id)?;
    if !catalog.branches.contains_key(&catalog.active) || !catalog.preferences.is_object() {
        return Err(Error::Invalid("invalid save catalog"));
    }
    let mut nodes = 0u64;
    let mut receipts = 0u64;
    loop {
        let raw = line(&mut reader)?;
        let row: Value = serde_json::from_slice(&raw)?;
        if row.get("sha256").is_some() {
            let expected = serde_json::json!({"nodes":nodes,"receipts":receipts,"sha256":hex::encode(digest.finalize())});
            if row != expected || nodes == 0 || !reader.fill_buf()?.is_empty() {
                return Err(Error::Invalid("invalid transfer footer"));
            }
            break;
        }
        digest.update(&raw);
        if row.get("node").is_some() {
            let s: Snapshot = serde_json::from_value(row)?;
            if receipts != 0
                || (nodes == 0 && s.node != 0)
                || s.node < catalog.next
                || s.state["step"] != s.step
                || s.summary["step"] != s.step
                || !s.private.is_object()
            {
                return Err(Error::Invalid("invalid snapshot"));
            }
            match s.parent {
                None if s.node == 0 && s.step == 0 => (),
                Some(id)
                    if id < s.node && catalog.node(tx, id)?.step.checked_add(1) == Some(s.step) => {
                }
                _ => return Err(Error::Invalid("invalid ancestry")),
            }
            let record = Node {
                parent: s.parent,
                step: s.step,
                state: blocks::store(tx, s.state)?,
                private: blocks::store(tx, s.private)?,
                summary: blocks::single(tx, &s.summary)?,
            };
            catalog.insert(tx, s.node, record)?;
            catalog.next = s
                .node
                .checked_add(1)
                .ok_or(Error::Invalid("node overflow"))?;
            nodes += 1;
        } else {
            let r: Receipt = serde_json::from_value(row)?;
            world::name(&r.digest)?;
            if !r.result.is_object() {
                return Err(Error::Invalid("invalid receipt result"));
            }
            if let Some(id) = r.result.get("node") {
                let step = catalog
                    .node(tx, id.as_u64().ok_or(Error::Invalid("receipt node"))?)?
                    .step;
                if r.result.get("step").is_some_and(|v| *v != step) {
                    return Err(Error::Invalid("receipt step"));
                }
            }
            world::save_receipt(tx, &r.request_id, &r.digest, r.result)?;
            receipts += 1;
        }
    }
    for (branch, pos) in &catalog.branches {
        world::name(branch)?;
        catalog.node(tx, pos.head)?;
    }
    for (tag, id) in &catalog.tags {
        world::name(tag)?;
        catalog.node(tx, *id)?;
    }
    world::publish(tx, &catalog)
}
