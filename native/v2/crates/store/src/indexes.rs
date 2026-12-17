//! Runtime supplies complete index rows via the transactional outbox. A reverse
//! mapping bounds replacement work to the old and new keys for this entity.
use crate::blocks::{links, Content, Hamt};
use crate::pages::Pages;
use crate::{EntityId, EntityRef, IndexHit, KernelError, NodeId, OutboxEntry, ScopeId, Value};
use meanwhile_model::ErrorCode;
use serde::{Deserialize, Serialize};
use sha2::Sha256;
use std::collections::BTreeMap;

#[derive(Clone, Default, Serialize, Deserialize)]
pub(crate) struct Index {
    ordered: Pages<(Vec<Value>, EntityId), u8>,
    search: Hamt<String, Pages<EntityId, u32>>,
    rows: Hamt<EntityId, Row>,
}

#[derive(Clone, Serialize, Deserialize)]
pub(crate) enum Row {
    Ordered(Vec<Value>),
    Search(BTreeMap<String, u32>),
}

pub(crate) struct Update<'a> {
    pub index: &'a str,
    pub id: &'a EntityId,
    pub row: Option<Row>,
}

impl<'a> Update<'a> {
    pub fn parse(entry: &'a OutboxEntry) -> Result<Option<Self>, KernelError> {
        let invalid = || KernelError::new(ErrorCode::SchemaInvalid, "invalid index outbox entry");
        match entry.kind.as_str() {
            "delivery_notify" => return Ok(None),
            "index_tombstone" | "index_upsert" => (),
            _ => {
                return Err(KernelError::new(
                    ErrorCode::SchemaInvalid,
                    "unknown outbox kind",
                ))
            }
        }
        let Some(EntityRef::Persistent { scope, id }) = &entry.entity else {
            return Err(invalid());
        };
        if scope != &entry.scope {
            return Err(invalid());
        }
        let Value::Map(fields) = &entry.payload else {
            return Err(invalid());
        };
        let Some(Value::Str(index)) = fields.get("index") else {
            return Err(invalid());
        };
        if index.is_empty() {
            return Err(invalid());
        }
        let row = if entry.kind == "index_tombstone" {
            None
        } else {
            Some(match (fields.get("key"), fields.get("terms")) {
                (Some(Value::List(key)), None) => Row::Ordered(key.clone()),
                (None, Some(Value::Map(terms))) => {
                    let mut frequencies = BTreeMap::new();
                    for (term, value) in terms {
                        let Value::Int(n) = value else {
                            return Err(invalid());
                        };
                        if *n <= 0 {
                            return Err(invalid());
                        }
                        frequencies.insert(term.clone(), u32::try_from(*n).map_err(|_| invalid())?);
                    }
                    Row::Search(frequencies)
                }
                _ => return Err(invalid()),
            })
        };
        Ok(Some(Self { index, id, row }))
    }
}

impl Index {
    pub fn is_empty(&self) -> bool {
        self.rows.is_empty()
    }
    pub fn replace(&mut self, id: &EntityId, row: Option<Row>) {
        match self.rows.remove(id) {
            Some(Row::Ordered(key)) => {
                self.ordered.remove(&(key, id.clone()));
            }
            Some(Row::Search(terms)) => {
                for term in terms.keys() {
                    let postings = self.search.entry(term);
                    postings.remove(id);
                    if postings.is_empty() {
                        self.search.remove(term);
                    }
                }
            }
            None => {}
        }
        let Some(row) = row else {
            return;
        };
        match &row {
            Row::Ordered(key) => self.ordered.insert((key.clone(), id.clone()), 0),
            Row::Search(terms) => {
                for (term, freq) in terms {
                    self.search.entry(term).insert(id.clone(), *freq);
                }
            }
        }
        self.rows.insert(id.clone(), row);
    }

    pub fn ordered(&self, scope: &ScopeId, prefix: &[Value]) -> Vec<IndexHit> {
        let lower = (prefix.to_vec(), EntityId::Node(NodeId(String::new())));
        self.ordered
            .from(&lower)
            .take_while(|((key, _), _)| key.starts_with(prefix))
            .map(|((key, id), _)| IndexHit {
                entity: persistent(scope, id),
                sort_key: key.clone(),
            })
            .collect()
    }
    pub fn postings(&self, scope: &ScopeId, term: &str) -> Vec<(EntityRef, u32)> {
        let Some(postings) = self.search.get(&term.to_owned()) else {
            return Vec::new();
        };
        postings
            .iter()
            .map(|(id, n)| (persistent(scope, id), *n))
            .collect()
    }
}

fn persistent(scope: &ScopeId, id: &EntityId) -> EntityRef {
    EntityRef::Persistent {
        scope: scope.clone(),
        id: id.clone(),
    }
}

impl Content for Row {
    fn encode(&self, h: &mut Sha256) {
        match self {
            Self::Ordered(key) => {
                0u8.encode(h);
                key.encode(h);
            }
            Self::Search(terms) => {
                1u8.encode(h);
                terms.encode(h);
            }
        }
    }
}
impl Content for Index {
    fn encode(&self, h: &mut Sha256) {
        self.ordered.encode(h);
        self.search.encode(h);
        self.rows.encode(h);
    }
    links!(ordered, search, rows);
}
