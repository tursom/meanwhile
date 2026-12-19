//! Value codec 1: single-byte tags, 64-bit numbers, u32 byte lengths for UTF-8
//! and u32 element counts for containers. Object keys are untagged strings.

use super::MAX_BYTES;
use serde_json::{Map, Value};

const NULL: u8 = 0;
const FALSE: u8 = 1;
const TRUE: u8 = 2;
const UINT: u8 = 3;
const NEGATIVE: u8 = 4;
// Tag 5 was used for floating point in the original MWBL codec.
const STRING: u8 = 6;
const ARRAY: u8 = 7;
const OBJECT: u8 = 8;
const FLOAT: u8 = 9;

const MAX_DEPTH: usize = 128;
const MAX_VALUES: usize = 262_144;

// A byte limit alone still allows millions of single-byte nulls to become Values.
struct Budget(usize);

impl Budget {
    fn consume(&mut self) -> Result<(), String> {
        self.0 = self.0.checked_sub(1).ok_or("too many values")?;
        Ok(())
    }

    fn container(&self, depth: usize, count: usize) -> Result<(), String> {
        if depth >= MAX_DEPTH {
            return Err("value nesting too deep".into());
        }
        if count > self.0 {
            return Err("too many values".into());
        }
        Ok(())
    }
}

pub(super) fn encode(value: &Value) -> Result<Vec<u8>, String> {
    let mut writer = Writer {
        data: Vec::new(),
        budget: Budget(MAX_VALUES),
    };
    writer.value(value, 0)?;
    Ok(writer.data)
}

struct Writer {
    data: Vec<u8>,
    budget: Budget,
}

impl Writer {
    fn put(&mut self, bytes: &[u8]) -> Result<(), String> {
        if bytes.len() > MAX_BYTES - self.data.len() {
            return Err("block too large".into());
        }
        self.data.extend_from_slice(bytes);
        Ok(())
    }

    fn string(&mut self, text: &str) -> Result<(), String> {
        let len = u32::try_from(text.len()).map_err(|_| "string too long")?;
        self.put(&len.to_le_bytes())?;
        self.put(text.as_bytes())
    }

    fn value(&mut self, value: &Value, depth: usize) -> Result<(), String> {
        self.budget.consume()?;
        match value {
            Value::Null => self.put(&[NULL]),
            Value::Bool(b) => self.put(&[if *b { TRUE } else { FALSE }]),
            Value::Number(n) => {
                let (tag, bytes) = if let Some(v) = n.as_u64() {
                    (UINT, v.to_le_bytes())
                } else if let Some(v) = n.as_i64() {
                    (NEGATIVE, v.to_le_bytes())
                } else {
                    let v = n
                        .as_f64()
                        .filter(|v| v.is_finite())
                        .ok_or("invalid float")?;
                    (FLOAT, if v == 0.0 { 0.0 } else { v }.to_le_bytes())
                };
                self.put(&[tag])?;
                self.put(&bytes)
            }
            Value::String(s) => {
                self.put(&[STRING])?;
                self.string(s)
            }
            Value::Array(items) => {
                self.budget.container(depth, items.len())?;
                self.put(&[ARRAY])?;
                self.put(&(items.len() as u32).to_le_bytes())?;
                for item in items {
                    self.value(item, depth + 1)?;
                }
                Ok(())
            }
            Value::Object(map) => {
                self.budget.container(depth, map.len())?;
                self.put(&[OBJECT])?;
                self.put(&(map.len() as u32).to_le_bytes())?;
                // Keep the same wire order even if a sibling enables preserve_order.
                let mut entries: Vec<_> = map.iter().collect();
                entries.sort_unstable_by_key(|(key, _)| *key);
                for (key, item) in entries {
                    self.string(key)?;
                    self.value(item, depth + 1)?;
                }
                Ok(())
            }
        }
    }
}

pub(super) fn decode(data: &[u8]) -> Result<Value, String> {
    let mut reader = Reader {
        data,
        budget: Budget(MAX_VALUES),
    };
    let result = reader.value(0)?;
    if !reader.data.is_empty() {
        return Err("trailing value bytes".into());
    }
    Ok(result)
}

struct Reader<'a> {
    data: &'a [u8],
    budget: Budget,
}

impl<'a> Reader<'a> {
    fn take<const N: usize>(&mut self) -> Result<[u8; N], String> {
        let (bytes, rest) = self.data.split_first_chunk().ok_or("truncated field")?;
        self.data = rest;
        Ok(*bytes)
    }

    fn string(&mut self) -> Result<&'a str, String> {
        let len = u32::from_le_bytes(self.take()?) as usize;
        let (bytes, rest) = self.data.split_at_checked(len).ok_or("truncated string")?;
        self.data = rest;
        std::str::from_utf8(bytes).map_err(|_| "invalid UTF-8".into())
    }

    // Grow collections only for values actually present, never reserve a wire count.
    fn count(&mut self, depth: usize) -> Result<usize, String> {
        let count = u32::from_le_bytes(self.take()?) as usize;
        self.budget.container(depth, count)?;
        Ok(count)
    }

    fn value(&mut self, depth: usize) -> Result<Value, String> {
        self.budget.consume()?;
        let [tag] = self.take()?;
        match tag {
            NULL => Ok(Value::Null),
            FALSE | TRUE => Ok(Value::Bool(tag == TRUE)),
            UINT => Ok(u64::from_le_bytes(self.take()?).into()),
            FLOAT => {
                let v = f64::from_le_bytes(self.take()?);
                if !v.is_finite() || v.to_bits() == (-0.0f64).to_bits() {
                    return Err("noncanonical float".into());
                }
                Ok(v.into())
            }
            NEGATIVE => {
                let n = i64::from_le_bytes(self.take()?);
                if n >= 0 {
                    return Err("noncanonical integer".into());
                }
                Ok(n.into())
            }
            STRING => Ok(self.string()?.into()),
            ARRAY => {
                let mut items = Vec::new();
                for _ in 0..self.count(depth)? {
                    items.push(self.value(depth + 1)?);
                }
                Ok(Value::Array(items))
            }
            OBJECT => {
                let mut map = Map::new();
                let mut previous = None;
                for _ in 0..self.count(depth)? {
                    let key = self.string()?;
                    if previous.is_some_and(|last| last >= key) {
                        return Err("duplicate or unsorted object key".into());
                    }
                    previous = Some(key);
                    map.insert(key.to_owned(), self.value(depth + 1)?);
                }
                Ok(Value::Object(map))
            }
            _ => Err("unknown value tag".into()),
        }
    }
}
