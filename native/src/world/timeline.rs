//! Node layout and bounded, snapshot-bound history queries.
use super::*;
use crate::storage::Scan;
use std::ops::ControlFlow::{self, Break, Continue};

const LIMIT: usize = 256;
const ALL: Scan<'static> = Scan {
    start: b"N",
    end: b"O",
    reverse: false,
};

fn key(id: u64) -> [u8; 9] {
    let mut k = [b'N'; 9];
    k[1..].copy_from_slice(&id.to_be_bytes());
    k
}

fn record(bytes: &[u8]) -> Result<Node> {
    Ok(serde_json::from_value(decode(NODE, bytes)?)?)
}

impl Engine {
    /// Offline copy of a complete decimal-key store. Preserve identity, all
    /// references and receipts, including history unreachable from any head.
    pub fn upgrade_nodes(&mut self, source: &mut Engine) -> Result<Value> {
        source.backend.run(false, |src| {
            let mut original: Catalog =
                serde_json::from_value(decode(META, &src.required(CATALOG)?)?)?;
            if original.node_count.is_some() {
                return Err(Error::Invalid("timeline already upgraded"));
            }
            let expected = original.check_timeline(src)?;
            self.backend.run(true, |dst| {
                let all = Scan {
                    start: b"",
                    end: b"\xff",
                    reverse: false,
                };
                dst.scan(all, &mut |_, _| {
                    Err(Error::Conflict("target must be empty"))
                })?;
                let mut count = 0;
                src.scan(all, &mut |k, v| {
                    match k {
                        CATALOG => (),
                        [b'N', ..] => {
                            dst.put(&key(original.id(k)?), v)?;
                            count = increment(count)?;
                        }
                        [b'B' | b'R', ..] => dst.put(k, v)?,
                        _ => return Err(Error::Invalid("unknown storage key")),
                    }
                    Ok(Continue(()))
                })?;
                original.node_count = Some(count);
                if original.check_timeline(dst)? != expected {
                    return Err(Error::Invalid("incomplete timeline copy"));
                }
                publish(dst, &original)
            })
        })
    }
}

impl Catalog {
    pub(crate) fn node(&self, tx: &dyn Records, id: u64) -> Result<Node> {
        let data = if self.node_count.is_some() {
            tx.required(&key(id))?
        } else {
            tx.required(format!("N{id}").as_bytes())?
        };
        record(&data)
    }

    pub(crate) fn insert(&mut self, tx: &mut dyn Records, id: u64, node: Node) -> Result<()> {
        let bytes = encode(NODE, &serde_json::to_value(node)?)?;
        let put = |tx: &mut dyn Records, k: &[u8]| {
            if tx.get(k)?.is_some() {
                return Err(Error::Conflict("existing node"));
            }
            tx.put(k, &bytes)
        };
        if let Some(n) = self.node_count {
            put(tx, &key(id))?;
            self.node_count = Some(increment(n)?);
        } else {
            put(tx, format!("N{id}").as_bytes())?;
        }
        Ok(())
    }

    fn id(&self, k: &[u8]) -> Result<u64> {
        let invalid = Error::Invalid("invalid node key");
        let id = if self.node_count.is_some() {
            u64::from_be_bytes(k[1..].try_into().map_err(|_| invalid)?)
        } else {
            std::str::from_utf8(&k[1..])
                .ok()
                .and_then(|s| s.parse::<u64>().ok())
                .filter(|id| format!("N{id}").as_bytes() == k)
                .ok_or(invalid)?
        };
        if id >= self.next {
            return Err(Error::Invalid("node beyond catalog"));
        }
        Ok(id)
    }

    pub(super) fn count(&self, tx: &dyn Records) -> Result<u64> {
        if let Some(n) = self.node_count {
            return Ok(n);
        }
        let mut n = 0;
        tx.scan(ALL, &mut |k, _| {
            self.id(k)?;
            n += 1;
            Ok(Continue(()))
        })?;
        Ok(n)
    }

    /// Visit every node, including detached history. The decreasing parent ID
    /// invariant rules out cycles. Cache just the previous row for linear runs.
    pub(super) fn check_timeline(&self, tx: &dyn Records) -> Result<Value> {
        let mut previous = None;
        let mut highest = 0;
        let mut count = 0;
        let mut root = false;
        tx.scan(ALL, &mut |k, v| {
            let id = self.id(k)?;
            let row = record(v)?;
            match row.parent {
                None if id == 0 && row.step == 0 => root = true,
                Some(p) if p < id => {
                    let step = match previous {
                        Some((last, step)) if last == p => step,
                        _ => self.node(tx, p)?.step,
                    };
                    if increment(step)? != row.step {
                        return Err(Error::Invalid("invalid parent step"));
                    }
                }
                _ => return Err(Error::Invalid("invalid node ancestry")),
            }
            previous = Some((id, row.step));
            highest = highest.max(id);
            count += 1;
            Ok(Continue(()))
        })?;
        if !root
            || increment(highest)? != self.next
            || self.node_count.is_some_and(|n| n != count)
            || !self.branches.contains_key(&self.active)
            || self.save_id.trim().is_empty()
        {
            return Err(Error::Invalid("invalid timeline catalog"));
        }
        for id in self
            .branches
            .values()
            .map(|pos| pos.head)
            .chain(self.tags.values().copied())
        {
            self.node(tx, id)?;
        }
        Ok(count.into())
    }

    // Keep the small-tree command for existing trusted callers. Never truncate.
    pub(super) fn small_tree(&self, tx: &dyn Records) -> Result<Value> {
        let page = Page {
            limit: LIMIT,
            reverse: false,
            ancestor: None,
            summaries: false,
        };
        let mut result = page.read(tx, self, &[], None)?;
        if !result["next_cursor"].is_null() {
            return Err(Error::Invalid("use node_page for large histories"));
        }
        Ok(result["rows"].take())
    }
}

pub(super) struct Page {
    pub limit: usize,
    pub ancestor: Option<u64>,
    pub reverse: bool,
    pub summaries: bool,
}

impl Page {
    // A cursor identifies the first unread ID. The digest binds the complete
    // catalog (including checkout and tags) and scope, never an open DB handle.
    fn cursor(&self, raw: &[u8], id: u64) -> String {
        let hash = Sha256::new()
            .chain_update(b"node-page/1")
            .chain_update(raw)
            .chain_update([self.reverse as u8, self.summaries as u8])
            .chain_update(self.ancestor.unwrap_or(u64::MAX).to_be_bytes())
            .chain_update(id.to_be_bytes())
            .finalize();
        format!("{id}:{}", hex::encode(hash))
    }

    /// Old keys have no numeric index. Probe consecutive IDs first, with a
    /// strict budget so that a sparse import cannot force billions of seeks.
    fn legacy(
        &self,
        tx: &dyn Records,
        catalog: &Catalog,
        first: Option<u64>,
        add: &mut dyn FnMut(u64, Node) -> Result<ControlFlow<()>>,
    ) -> Result<()> {
        let mut id = first.unwrap_or(if self.reverse {
            catalog.next.saturating_sub(1)
        } else {
            0
        });
        for _ in 0..=self.limit * 2 {
            if id >= catalog.next {
                return Ok(());
            }
            if let Some(bytes) = tx.get(format!("N{id}").as_bytes())? {
                if add(id, record(&bytes)?)?.is_break() {
                    return Ok(());
                }
            }
            if self.reverse && id == 0 {
                return Ok(());
            }
            id = if self.reverse { id - 1 } else { id + 1 };
        }
        // Only sparse legacy ranges need a compatibility scan. Never collect
        // more than a page of IDs or decode unrelated nodes.
        let mut ids = std::collections::BTreeSet::new();
        tx.scan(ALL, &mut |k, _| {
            let candidate = catalog.id(k)?;
            if (self.reverse && candidate <= id) || (!self.reverse && candidate >= id) {
                ids.insert(candidate);
                if ids.len() > self.limit + 1 {
                    if self.reverse {
                        ids.pop_first();
                    } else {
                        ids.pop_last();
                    }
                }
            }
            Ok(Continue(()))
        })?;
        while let Some(id) = if self.reverse {
            ids.pop_last()
        } else {
            ids.pop_first()
        } {
            if add(id, catalog.node(tx, id)?)?.is_break() {
                break;
            }
        }
        Ok(())
    }

    pub(super) fn read(
        &self,
        tx: &dyn Records,
        catalog: &Catalog,
        raw: &[u8],
        cursor: Option<String>,
    ) -> Result<Value> {
        if !(1..=LIMIT).contains(&self.limit)
            || self
                .ancestor
                .is_some_and(|id| !self.reverse || id >= catalog.next)
        {
            return Err(Error::Invalid("invalid node page limit or direction"));
        }
        let first = match cursor {
            None => self.ancestor,
            Some(s) => Some(
                s.split_once(':')
                    .and_then(|(id, _)| id.parse::<u64>().ok())
                    .filter(|id| *id < catalog.next && self.cursor(raw, *id) == s)
                    .ok_or(Error::Invalid("invalid or stale node cursor"))?,
            ),
        };
        let mut rows = Vec::with_capacity(self.limit);
        let mut next = None;
        let mut add = |id, node: Node| -> Result<ControlFlow<()>> {
            if rows.len() == self.limit {
                next = Some(self.cursor(raw, id));
                return Ok(Break(()));
            }
            let mut row = vec![
                Value::from(id),
                Value::from(node.parent),
                Value::from(node.step),
            ];
            if self.summaries {
                let mut summary = blocks::read(tx, &node.summary, &[])?;
                row.push(
                    summary
                        .get_mut("timeline")
                        .map(Value::take)
                        .unwrap_or(Value::Null),
                );
            }
            rows.push(Value::Array(row));
            Ok(Continue(()))
        };
        if self.ancestor.is_some() {
            let mut current = first;
            while let Some(id) = current {
                let node = catalog.node(tx, id)?;
                current = node.parent;
                if current.is_some_and(|p| p >= id) {
                    return Err(Error::Invalid("invalid ancestry"));
                }
                if add(id, node)?.is_break() {
                    break;
                }
            }
        } else if catalog.node_count.is_none() {
            self.legacy(tx, catalog, first, &mut add)?;
        } else {
            let mut range = Scan {
                reverse: self.reverse,
                ..ALL
            };
            let bound;
            if let Some(at) = first {
                if self.reverse {
                    bound = key(increment(at)?);
                    range.end = &bound;
                } else {
                    bound = key(at);
                    range.start = &bound;
                }
            }
            tx.scan(range, &mut |k, v| add(catalog.id(k)?, record(v)?))?;
        }
        let mut result = json!({"next_cursor":next});
        result["rows"] = Value::Array(rows);
        Ok(result)
    }
}
