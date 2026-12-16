//! C holds the counters and checkout. F<name> and T<name> are independent
//! branch positions and tags. Only legacy catalogs carry the two maps inline.
use super::*;
use crate::storage::Scan;
use std::ops::ControlFlow::Continue;

#[cfg(test)]
mod tests;

const BRANCH: u8 = 13;
const TAG: u8 = 14;
const BRANCHES: Scan<'static> = Scan {
    start: b"F",
    end: b"G",
    reverse: false,
};
const TAGS: Scan<'static> = Scan {
    start: b"T",
    end: b"U",
    reverse: false,
};

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Index {
    branches: u64,
    tags: u64,
    // Invalidate a timeline cursor even when only an inactive head moved.
    revision: u64,
}

fn key(prefix: u8, label: &str) -> Result<Vec<u8>> {
    name(label)?;
    Ok([&[prefix][..], label.as_bytes()].concat())
}

fn visit_refs<T: serde::de::DeserializeOwned>(
    tx: &dyn Records,
    range: Scan<'_>,
    kind: u8,
    expected: u64,
    mut visit: impl FnMut(&str, T) -> Result<()>,
) -> Result<()> {
    let mut count = 0;
    tx.scan(range, &mut |k, v| {
        let label = std::str::from_utf8(&k[1..]).map_err(|_| Error::Invalid("reference name"))?;
        name(label)?;
        visit(label, serde_json::from_value(decode(kind, v)?)?)?;
        count = increment(count)?;
        Ok(Continue(()))
    })?;
    if count != expected {
        return Err(Error::Invalid("reference count mismatch"));
    }
    Ok(())
}

impl Catalog {
    pub(super) fn load(tx: &dyn Records) -> Result<Self> {
        Self::parse(&tx.required(CATALOG)?)
    }

    pub(super) fn parse(raw: &[u8]) -> Result<Self> {
        let mut value = decode(META, raw)?;
        let fields = value.as_object_mut().ok_or(Error::Invalid("catalog"))?;
        let Some(index) = fields.remove("refs_v1") else {
            return Ok(serde_json::from_value(value)?);
        };
        if fields.contains_key("branches") || fields.contains_key("tags") {
            return Err(Error::Invalid("mixed reference layouts"));
        }
        fields.insert("branches".into(), json!({}));
        fields.insert("tags".into(), json!({}));
        let mut catalog: Self = serde_json::from_value(value)?;
        catalog.refs = Some(serde_json::from_value(index)?);
        Ok(catalog)
    }

    /// New stores and the first successful catalog write in an old store
    /// install all initial references in the same atomic transaction as C.
    pub(super) fn persist(&self, tx: &mut dyn Records) -> Result<()> {
        let index = if let Some(index) = &self.refs {
            Index {
                branches: index.branches,
                tags: index.tags,
                revision: increment(index.revision)?,
            }
        } else {
            self.require_empty_refs(tx)?;
            for (label, pos) in &self.branches {
                tx.put(
                    &key(b'F', label)?,
                    &encode(BRANCH, &serde_json::to_value(pos)?)?,
                )?;
            }
            for (label, id) in &self.tags {
                tx.put(&key(b'T', label)?, &encode(TAG, &json!(id))?)?;
            }
            Index {
                branches: self.branches.len() as u64,
                tags: self.tags.len() as u64,
                revision: 0,
            }
        };
        let mut value = serde_json::to_value(self)?;
        let fields = value.as_object_mut().unwrap();
        fields.remove("branches");
        fields.remove("tags");
        fields.insert("refs_v1".into(), serde_json::to_value(index)?);
        tx.put(CATALOG, &encode(META, &value)?)
    }

    fn require_empty_refs(&self, tx: &dyn Records) -> Result<()> {
        for range in [BRANCHES, TAGS] {
            tx.scan(range, &mut |_, _| {
                Err(Error::Invalid("unexpected reference records"))
            })?;
        }
        Ok(())
    }

    pub(super) fn branch(&self, tx: &dyn Records, label: &str) -> Result<Option<Position>> {
        if self.refs.is_none() {
            return Ok(self.branches.get(label).cloned());
        }
        tx.get(&key(b'F', label)?)?
            .map(|raw| Ok(serde_json::from_value(decode(BRANCH, &raw)?)?))
            .transpose()
    }

    fn tag(&self, tx: &dyn Records, label: &str) -> Result<Option<u64>> {
        if self.refs.is_none() {
            return Ok(self.tags.get(label).copied());
        }
        tx.get(&key(b'T', label)?)?
            .map(|raw| Ok(serde_json::from_value(decode(TAG, &raw)?)?))
            .transpose()
    }

    pub(super) fn fork(&mut self, tx: &mut dyn Records, label: String, head: u64) -> Result<()> {
        if self.branch(tx, &label)?.is_some() {
            return Err(Error::Conflict("branch exists"));
        }
        let pos = Position { head, revision: 0 };
        if let Some(index) = &mut self.refs {
            index.branches = increment(index.branches)?;
            tx.put(
                &key(b'F', &label)?,
                &encode(BRANCH, &serde_json::to_value(pos)?)?,
            )?;
        } else {
            self.branches.insert(label, pos);
        }
        Ok(())
    }

    pub(super) fn add_tag(&mut self, tx: &mut dyn Records, label: String, id: u64) -> Result<()> {
        if self.tag(tx, &label)?.is_some() {
            return Err(Error::Conflict("tag exists"));
        }
        if let Some(index) = &mut self.refs {
            index.tags = increment(index.tags)?;
            tx.put(&key(b'T', &label)?, &encode(TAG, &json!(id))?)?;
        } else {
            self.tags.insert(label, id);
        }
        Ok(())
    }

    pub(super) fn advance(
        &mut self,
        tx: &mut dyn Records,
        branch: &str,
        expected: &Position,
        target: u64,
    ) -> Result<()> {
        let mut current = self.branch(tx, branch)?.ok_or(Error::Missing)?;
        if &current != expected {
            return Err(Error::Conflict("stale position"));
        }
        current.head = target;
        current.revision = increment(current.revision)?;
        if self.active == branch {
            self.active_revision = increment(self.active_revision)?;
        }
        if self.refs.is_some() {
            tx.put(
                &key(b'F', branch)?,
                &encode(BRANCH, &serde_json::to_value(current)?)?,
            )?;
        } else {
            self.branches.insert(branch.to_owned(), current);
        }
        Ok(())
    }

    pub(super) fn selected(
        &self,
        tx: &dyn Records,
        branch: Option<&str>,
        tag: Option<&str>,
    ) -> Result<Value> {
        let label = branch.unwrap_or(&self.active);
        let mut result = serde_json::to_value(self)?;
        result["branches"] = json!({});
        result["tags"] = json!({});
        if let Some(pos) = self.branch(tx, label)? {
            result["branches"][label] = serde_json::to_value(pos)?;
        }
        if let Some(tag) = tag {
            if let Some(id) = self.tag(tx, tag)? {
                result["tags"][tag] = id.into();
            }
        }
        result["branch_count"] = self
            .refs
            .as_ref()
            .map_or(self.branches.len() as u64, |r| r.branches)
            .into();
        result["tag_count"] = self
            .refs
            .as_ref()
            .map_or(self.tags.len() as u64, |r| r.tags)
            .into();
        Ok(result)
    }

    pub(super) fn info(&self, tx: &dyn Records) -> Result<Value> {
        let mut value = serde_json::to_value(self)?;
        if let Some(index) = &self.refs {
            visit_refs(
                tx,
                BRANCHES,
                BRANCH,
                index.branches,
                |label, pos: Position| {
                    value["branches"][label] = serde_json::to_value(pos)?;
                    Ok(())
                },
            )?;
            visit_refs(tx, TAGS, TAG, index.tags, |label, id: u64| {
                value["tags"][label] = id.into();
                Ok(())
            })?;
        }
        Ok(value)
    }

    pub(super) fn check_refs(&self, tx: &dyn Records) -> Result<()> {
        if self.branch(tx, &self.active)?.is_none() {
            return Err(Error::Invalid("missing active branch"));
        }
        if let Some(index) = &self.refs {
            visit_refs(tx, BRANCHES, BRANCH, index.branches, |_, pos: Position| {
                self.node(tx, pos.head).map(|_| ())
            })?;
            visit_refs(tx, TAGS, TAG, index.tags, |_, id: u64| {
                self.node(tx, id).map(|_| ())
            })?;
        } else {
            self.require_empty_refs(tx)?;
            for id in self
                .branches
                .values()
                .map(|pos| pos.head)
                .chain(self.tags.values().copied())
            {
                self.node(tx, id)?;
            }
        }
        Ok(())
    }
}
