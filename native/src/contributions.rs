//! Native contribution identity and replay decision. Storage owns the immutable
//! payload; this layer never infers a source from text or traversal order.
use crate::{Error, Result};
use serde::Serialize;
use serde_json::{json, Value};

pub(crate) struct Identity<'a> {
    pub scope: &'a Value,
    pub target: &'a Value,
    pub slot: &'a str,
    pub receipt: u64,
    pub event: &'a str,
    pub rule: &'a str,
    pub version: u64,
    pub site: &'a str,
}

impl Identity<'_> {
    /// Mirrors runtime.reducers.contribution_key for trusted local receipts.
    pub fn key(&self) -> Result<String> {
        Ok(serde_json::to_string(&json!({
            "scope": self.scope, "target": self.target, "slot": self.slot,
            "source": {"receipt": format!("local{}", self.receipt)}, "event": self.event,
            "rule": {"id": self.rule, "version": self.version}, "site": self.site,
        }))?)
    }
}

/// Per-candidate work allowance. Never evict durable receipts to free capacity.
pub(crate) struct Batch {
    records: usize,
    bytes: usize,
}

impl Default for Batch {
    fn default() -> Self {
        Self {
            records: 4096,
            bytes: 1 << 20,
        }
    }
}

impl Batch {
    pub fn accept<T: Eq + Serialize>(
        &mut self,
        key: &str,
        old: Option<&T>,
        proposed: &T,
    ) -> Result<bool> {
        if let Some(value) = old {
            return if value == proposed {
                Ok(false)
            } else {
                Err(Error::Invalid("conflicting contribution replay"))
            };
        }
        let size = key.len() + serde_json::to_vec(proposed)?.len();
        if self.records == 0 || size > self.bytes {
            return Err(Error::Invalid("contribution batch budget exceeded"));
        }
        self.records -= 1;
        self.bytes -= size;
        Ok(true)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn replay_is_free_but_conflicts_are_never_ignored() {
        for mut batch in [
            Batch {
                records: 1,
                bytes: 100,
            },
            Batch {
                records: 2,
                bytes: 2,
            },
        ] {
            assert!(batch.accept("a", None, &1).unwrap());
            assert!(!batch.accept("a", Some(&1), &1).unwrap());
            assert!(matches!(
                batch.accept("a", Some(&1), &2),
                Err(Error::Invalid("conflicting contribution replay"))
            ));
            assert!(matches!(
                batch.accept("b", None, &1),
                Err(Error::Invalid("contribution batch budget exceeded"))
            ));
        }
    }
}
