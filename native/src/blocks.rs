//! Copy-on-write directories. Large dictionaries are partitioned by key hash,
//! independent of insertion order. An unmodified sibling is never read on edit.
use crate::{encode, storage::Records, Error, Result};
use meanwhile_codec::{address as digest, decode_at};
use serde_json::{Map, Value};
use sha2::{Digest, Sha256};
use std::collections::BTreeMap;

const LEAF: u8 = 1;
const DIRECTORY: u8 = 2;
const SHARDS: u8 = 3;
const FANOUT: usize = 64;
const MAX_DEPTH: usize = 96;

type Object = Map<String, Value>;

fn key(cid: &str) -> Result<Vec<u8>> {
    let mut buf = vec![b'B'; 33];
    hex::decode_to_slice(cid, &mut buf[1..]).map_err(|_| Error::Invalid("bad block reference"))?;
    Ok(buf)
}

fn block(tx: &mut dyn Records, kind: u8, value: &Value) -> Result<String> {
    let data = encode(kind, value)?;
    let cid = hex::encode(digest(&data).map_err(Error::Codec)?);
    let k = key(&cid)?;
    if let Some(old) = tx.get(&k)? {
        if old != data {
            let (previous_kind, previous) = decode_at(&k[1..], &old).map_err(Error::Codec)?;
            if previous_kind != kind || previous != *value {
                return Err(Error::Invalid("inconsistent content address"));
            }
        }
    } else {
        tx.put(&k, &data)?;
    }
    Ok(cid)
}

fn load(tx: &dyn Records, cid: &str) -> Result<(u8, Value)> {
    let k = key(cid)?;
    let data = tx.required(&k)?;
    let (kind, value) = decode_at(&k[1..], &data).map_err(Error::Codec)?;
    if !matches!(kind, LEAF | DIRECTORY | SHARDS) {
        return Err(Error::Invalid("unknown block type"));
    }
    Ok((kind, value))
}

fn bucket(name: &str, depth: usize) -> Result<String> {
    let digest = Sha256::digest(name.as_bytes());
    Ok(format!(
        "{:x}",
        digest
            .get(depth)
            .ok_or(Error::Invalid("hash partition too deep"))?
            & 15
    ))
}

fn partition(map: Object, depth: usize) -> Result<BTreeMap<String, Object>> {
    let mut rows = BTreeMap::<String, Object>::new();
    for (name, value) in map {
        rows.entry(bucket(&name, depth)?)
            .or_default()
            .insert(name, value);
    }
    Ok(rows)
}

pub(crate) fn store(tx: &mut dyn Records, value: Value) -> Result<String> {
    store_at(tx, value, 0, 0)
}

pub(crate) fn single(tx: &mut dyn Records, value: &Value) -> Result<String> {
    block(tx, LEAF, value)
}

fn store_at(tx: &mut dyn Records, value: Value, level: usize, hash_depth: usize) -> Result<String> {
    if level > MAX_DEPTH {
        return Err(Error::Invalid("world too deep"));
    }
    let Value::Object(map) = value else {
        return block(tx, LEAF, &value);
    };
    let mut refs = Object::new();
    if map.len() > FANOUT {
        for (slot, rows) in partition(map, hash_depth)? {
            refs.insert(
                slot,
                Value::String(store_at(tx, Value::Object(rows), level, hash_depth + 1)?),
            );
        }
        return block(tx, SHARDS, &Value::Object(refs));
    }
    // Always separate state families. Keep small components and shard pages packed.
    if level > 0
        && !map
            .values()
            .any(|v| v.as_object().is_some_and(|o| o.len() > FANOUT))
    {
        let packed = Value::Object(map);
        let target = if hash_depth > 0 { 64 * 1024 } else { 4096 };
        if serde_json::to_vec(&packed)?.len() <= target {
            return block(tx, LEAF, &packed);
        }
        let Value::Object(children) = packed else {
            unreachable!()
        };
        return directory(tx, children, level);
    }
    directory(tx, map, level)
}

fn directory(tx: &mut dyn Records, map: Object, level: usize) -> Result<String> {
    let mut refs = Object::new();
    for (name, v) in map {
        refs.insert(name, Value::String(store_at(tx, v, level + 1, 0)?));
    }
    block(tx, DIRECTORY, &Value::Object(refs))
}

fn address(v: &Value) -> Result<&str> {
    v.as_str().ok_or(Error::Invalid("invalid directory entry"))
}

pub(crate) fn read(tx: &dyn Records, cid: &str, path: &[String]) -> Result<Value> {
    read_at(tx, cid, path, 0, 0)
}

/// Read selected top-level keys, decoding each shared shard only once. An absent
/// field is omitted; a missing referenced block is still an integrity error.
pub(crate) fn read_keys(tx: &dyn Records, cid: &str, keys: &[String]) -> Result<Value> {
    fn collect(
        tx: &dyn Records,
        cid: &str,
        keys: Vec<&String>,
        depth: usize,
        out: &mut Object,
    ) -> Result<()> {
        let (kind, value) = load(tx, cid)?;
        let Value::Object(mut entries) = value else {
            return Err(Error::Invalid("invalid key directory"));
        };
        if kind == SHARDS {
            let mut groups = BTreeMap::<String, Vec<&String>>::new();
            for name in keys {
                groups.entry(bucket(name, depth)?).or_default().push(name);
            }
            for (slot, group) in groups {
                if let Some(link) = entries.get(&slot) {
                    collect(tx, address(link)?, group, depth + 1, out)?;
                }
            }
        } else {
            for name in keys {
                if let Some(item) = entries.remove(name) {
                    let result = if kind == LEAF {
                        item
                    } else {
                        read_at(tx, address(&item)?, &[], 1, 0)?
                    };
                    out.insert(name.clone(), result);
                }
            }
        }
        Ok(())
    }
    if keys.is_empty() || keys.len() > 256 {
        return Err(Error::Invalid("invalid batch key count"));
    }
    let mut out = Object::new();
    collect(tx, cid, keys.iter().collect(), 0, &mut out)?;
    Ok(Value::Object(out))
}

fn read_at(
    tx: &dyn Records,
    cid: &str,
    path: &[String],
    level: usize,
    hash_depth: usize,
) -> Result<Value> {
    if level > MAX_DEPTH || hash_depth > 32 {
        return Err(Error::Invalid("invalid world depth"));
    }
    let (kind, mut value) = load(tx, cid)?;
    if kind == LEAF {
        for field in path {
            value = value.get_mut(field).ok_or(Error::Missing)?.take();
        }
        return Ok(value);
    }
    let Value::Object(entries) = value else {
        return Err(Error::Invalid("invalid directory"));
    };
    let sharded = kind == SHARDS;
    let (next, depth) = if sharded {
        (level, hash_depth + 1)
    } else {
        (level + 1, 0)
    };
    if let Some((field, tail)) = path.split_first() {
        let slot = if sharded {
            bucket(field, hash_depth)?
        } else {
            field.clone()
        };
        let child = entries.get(&slot).ok_or(Error::Missing)?;
        return read_at(
            tx,
            address(child)?,
            if sharded { path } else { tail },
            next,
            depth,
        );
    }
    let mut result = Object::new();
    for (field, link) in entries {
        let child = read_at(tx, address(&link)?, &[], next, depth)?;
        if sharded {
            let Value::Object(rows) = child else {
                return Err(Error::Invalid("invalid shard"));
            };
            for (k, v) in rows {
                if bucket(&k, hash_depth)? != field {
                    return Err(Error::Invalid("misplaced key"));
                }
                result.insert(k, v);
            }
        } else {
            result.insert(field, child);
        }
    }
    Ok(Value::Object(result))
}

/// An edit trie groups all writes to the same leaf before encoding. `None` is a
/// deletion, distinct from setting a JSON null. Reject ambiguous overlapping paths.
#[derive(Default)]
pub(crate) struct Changes {
    replace: Option<Option<Value>>,
    children: BTreeMap<String, Changes>,
}

impl Changes {
    /// Compare typed leaves, not merely JSON-equivalent values (notably -0.0).
    pub(crate) fn between(before: &Value, after: Value) -> Result<Self> {
        fn diff(before: &Value, after: Value, depth: usize) -> Result<Changes> {
            if depth > MAX_DEPTH {
                return Err(Error::Invalid("world too deep"));
            }
            let mut changes = Changes::default();
            match (before, after) {
                (Value::Object(old), Value::Object(new)) => {
                    for key in old.keys().filter(|key| !new.contains_key(*key)) {
                        changes.children.insert(
                            key.clone(),
                            Changes {
                                replace: Some(None),
                                ..Default::default()
                            },
                        );
                    }
                    for (key, v) in new {
                        let child = match old.get(&key) {
                            Some(previous) => diff(previous, v, depth + 1)?,
                            None => Changes {
                                replace: Some(Some(v)),
                                ..Default::default()
                            },
                        };
                        if child.replace.is_some() || !child.children.is_empty() {
                            changes.children.insert(key, child);
                        }
                    }
                }
                (old, new) => {
                    if old != &new
                        || ((new.is_array() || new.is_f64())
                            && serde_json::to_vec(old)? != serde_json::to_vec(&new)?)
                    {
                        changes.replace = Some(Some(new));
                    }
                }
            }
            Ok(changes)
        }
        if !before.is_object() || !after.is_object() {
            return Err(Error::Invalid("expected object snapshot"));
        }
        diff(before, after, 0)
    }

    pub fn add(&mut self, path: Vec<String>, value: Option<Value>) -> Result<()> {
        if path.len() > MAX_DEPTH {
            return Err(Error::Invalid("edit path too long"));
        }
        let mut at = self;
        for k in path {
            if at.replace.is_some() {
                return Err(Error::Invalid("overlapping edits"));
            }
            at = at.children.entry(k).or_default();
        }
        if at.replace.is_some() || !at.children.is_empty() {
            return Err(Error::Invalid("overlapping edits"));
        }
        at.replace = Some(value);
        Ok(())
    }

    fn apply(self, v: &mut Value) -> Result<()> {
        let map = v.as_object_mut().ok_or(Error::Invalid("not an object"))?;
        for (k, op) in self.children {
            match op.replace {
                Some(Some(value)) => {
                    map.insert(k, value);
                }
                Some(None) => {
                    map.remove(&k).ok_or(Error::Missing)?;
                }
                None => op.apply(map.get_mut(&k).ok_or(Error::Missing)?)?,
            }
        }
        Ok(())
    }

    pub fn update(self, tx: &mut dyn Records, cid: &str) -> Result<String> {
        self.update_at(tx, cid, 0, 0)
    }

    fn update_at(
        self,
        tx: &mut dyn Records,
        cid: &str,
        level: usize,
        depth: usize,
    ) -> Result<String> {
        if let Some(replacement) = self.replace {
            return store_at(
                tx,
                replacement.ok_or(Error::Invalid("cannot remove root"))?,
                level,
                depth,
            );
        }
        if self.children.is_empty() {
            return Ok(cid.to_owned());
        }
        let (kind, mut value) = load(tx, cid)?;
        if kind == LEAF {
            self.apply(&mut value)?;
            return store_at(tx, value, level, depth);
        }
        let map = value
            .as_object_mut()
            .ok_or(Error::Invalid("invalid directory"))?;
        if kind == SHARDS {
            let mut groups = BTreeMap::<String, Changes>::new();
            for (k, edit) in self.children {
                groups
                    .entry(bucket(&k, depth)?)
                    .or_default()
                    .children
                    .insert(k, edit);
            }
            for (slot, edits) in groups {
                let changed = if let Some(link) = map.get(&slot) {
                    edits.update_at(tx, address(link)?, level, depth + 1)?
                } else {
                    let mut empty = Value::Object(Object::new());
                    edits.apply(&mut empty)?;
                    store_at(tx, empty, level, depth + 1)?
                };
                map.insert(slot, Value::String(changed));
            }
        } else {
            for (field, edit) in self.children {
                let link = match edit.replace {
                    Some(Some(v)) => store_at(tx, v, level + 1, 0)?,
                    Some(None) => {
                        map.remove(&field).ok_or(Error::Missing)?;
                        continue;
                    }
                    None => edit.update_at(
                        tx,
                        address(map.get(&field).ok_or(Error::Missing)?)?,
                        level + 1,
                        0,
                    )?,
                };
                map.insert(field, Value::String(link));
            }
            if map.len() > FANOUT {
                // A growing directory crosses the split threshold only once.
                let mut data = Object::new();
                for (field, link) in map.iter() {
                    data.insert(field.clone(), read(tx, address(link)?, &[])?);
                }
                return store_at(tx, Value::Object(data), level, depth);
            }
        }
        block(tx, kind, &value)
    }
}
