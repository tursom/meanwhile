//! Runtime supplies complete index rows via the transactional outbox. Only
//! ordered rows need a reverse mapping; documents are keyed by entity already.
use crate::blocks::{links, Content, Hamt, Loader};
use crate::pages::Pages;
use crate::{EntityId, EntityRef, IndexHit, KernelError, NodeId, OutboxEntry, ScopeId, Value};
use meanwhile_model::ErrorCode;
use serde::{Deserialize, Serialize};
use sha2::Sha256;

#[derive(Clone, Default, Serialize, Deserialize)]
pub(crate) struct Index {
    ordered: Pages<(Vec<Value>, EntityId), u8>,
    documents: Pages<EntityId, String>,
    ordered_keys: Hamt<EntityId, OrderedKey>,
}

#[derive(Clone, Serialize, Deserialize)]
struct OrderedKey(Vec<Value>);

pub(crate) enum Row {
    Ordered(Vec<Value>),
    Search(String),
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
            Some(match (fields.get("key"), fields.get("document")) {
                (Some(Value::List(key)), None) => Row::Ordered(key.clone()),
                (None, Some(Value::Str(text))) => Row::Search(text.clone()),
                _ => return Err(invalid()),
            })
        };
        Ok(Some(Self { index, id, row }))
    }
}

impl Index {
    pub fn ordered_at(
        &self,
        scope: &ScopeId,
        prefix: &[Value],
        loader: &mut impl Loader,
    ) -> Result<Vec<IndexHit>, KernelError> {
        let lower = (prefix.to_vec(), EntityId::Node(NodeId(String::new())));
        let mut hits = vec![];
        self.ordered.visit(Some(&lower), loader, |(key, id), _| {
            if !key.starts_with(prefix) {
                return false;
            }
            hits.push(IndexHit {
                entity: persistent(scope, id),
                sort_key: key.clone(),
            });
            true
        })?;
        Ok(hits)
    }
    pub fn documents_at(
        &self,
        scope: &ScopeId,
        loader: &mut impl Loader,
    ) -> Result<Vec<(EntityRef, String)>, KernelError> {
        let mut documents = vec![];
        self.documents.visit(None, loader, |id, text| {
            documents.push((persistent(scope, id), text.clone()));
            true
        })?;
        Ok(documents)
    }
    pub fn is_empty(&self) -> bool {
        self.ordered_keys.is_empty() && self.documents.is_empty()
    }
    pub fn replace(
        &mut self,
        id: &EntityId,
        row: Option<Row>,
        loader: &mut impl Loader,
    ) -> Result<(), KernelError> {
        if !self.ordered_keys.is_empty() {
            self.ordered_keys.resolve_key(id, true, loader)?;
            if let Some(OrderedKey(key)) = self.ordered_keys.remove(id) {
                let key = (key, id.clone());
                self.ordered.resolve_key(&key, loader)?;
                self.ordered.remove(&key);
            }
        }
        self.documents.resolve_key(id, loader)?;
        if let Some(Row::Search(text)) = row {
            self.documents.insert(id.clone(), text);
            return Ok(());
        }
        self.documents.remove(id);
        if let Some(Row::Ordered(key)) = row {
            self.ordered_keys
                .insert(id.clone(), OrderedKey(key.clone()));
            let key = (key, id.clone());
            self.ordered.resolve_key(&key, loader)?;
            self.ordered.insert(key, 0);
        }
        Ok(())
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
}

fn persistent(scope: &ScopeId, id: &EntityId) -> EntityRef {
    EntityRef::Persistent {
        scope: scope.clone(),
        id: id.clone(),
    }
}

impl Content for OrderedKey {
    fn heap_bytes(&self) -> usize {
        self.0.heap_bytes()
    }
    fn encode(&self, h: &mut Sha256) {
        // Keep the ordered row tag in its content hash.
        0u8.encode(h);
        self.0.encode(h);
    }
}
impl Content for Index {
    fn encode(&self, h: &mut Sha256) {
        self.ordered.encode(h);
        self.documents.encode(h);
        self.ordered_keys.encode(h);
    }
    links!(ordered, documents, ordered_keys);
}
