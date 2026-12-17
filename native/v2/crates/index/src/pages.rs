//! In-memory page maintenance. Store-backed readers can use the query engine
//! directly without constructing a second copy of these maps.

use crate::{postings, IndexHit, IndexPageReader};
use meanwhile_model::{EntityRef, ErrorCode, Generation, KernelError, ScopeId, Value};
use std::collections::{BTreeMap, BTreeSet};

/// One ordered index in one partition. The caller evaluates the spec's filter
/// and removes rows that no longer satisfy it.
pub struct OrderedIndex {
    order_by: Vec<String>,
    rows: BTreeMap<Vec<Value>, BTreeSet<EntityRef>>,
    keys: BTreeMap<EntityRef, Vec<Value>>,
}

impl OrderedIndex {
    pub fn new(order_by: Vec<String>) -> Self {
        Self {
            order_by,
            rows: BTreeMap::new(),
            keys: BTreeMap::new(),
        }
    }

    /// Materialize the whole key before replacing a previous row. `entity_id`
    /// denotes the typed reference. Equal keys always break ties by entity.
    pub fn upsert(
        &mut self,
        entity: EntityRef,
        fields: &BTreeMap<String, Value>,
    ) -> Result<(), KernelError> {
        let key = self
            .order_by
            .iter()
            .map(|field| {
                if field == "entity_id" {
                    Ok(Value::Ref(entity.clone()))
                } else {
                    fields.get(field).cloned().ok_or_else(|| {
                        KernelError::new(
                            ErrorCode::SchemaInvalid,
                            format!("missing index field {field}"),
                        )
                    })
                }
            })
            .collect::<Result<Vec<_>, _>>()?;
        self.remove(&entity);
        self.rows
            .entry(key.clone())
            .or_default()
            .insert(entity.clone());
        self.keys.insert(entity, key);
        Ok(())
    }

    pub fn remove(&mut self, entity: &EntityRef) {
        if let Some(key) = self.keys.remove(entity) {
            if let Some(bucket) = self.rows.get_mut(&key) {
                bucket.remove(entity);
                if bucket.is_empty() {
                    self.rows.remove(&key);
                }
            }
        }
    }

    pub fn entries(&self, prefix: &[Value]) -> Vec<IndexHit> {
        self.rows
            .range(prefix.to_vec()..)
            .take_while(|(key, _)| key.starts_with(prefix))
            .flat_map(|(key, entities)| {
                entities.iter().map(|entity| IndexHit {
                    entity: entity.clone(),
                    sort_key: key.clone(),
                })
            })
            .collect()
    }
}

/// One inverted index in one partition, with forward keys for replacement.
#[derive(Default)]
pub struct SearchIndex {
    terms: BTreeMap<String, BTreeMap<EntityRef, u32>>,
    keys: BTreeMap<EntityRef, Vec<String>>,
}

impl SearchIndex {
    pub fn upsert(&mut self, entity: EntityRef, text: &str) {
        self.remove(&entity);
        let mut keys = Vec::new();
        for (term, freq) in postings(text) {
            self.terms
                .entry(term.clone())
                .or_default()
                .insert(entity.clone(), freq);
            keys.push(term);
        }
        if !keys.is_empty() {
            self.keys.insert(entity, keys);
        }
    }

    pub fn remove(&mut self, entity: &EntityRef) {
        if let Some(keys) = self.keys.remove(entity) {
            for term in keys {
                if let Some(bucket) = self.terms.get_mut(&term) {
                    bucket.remove(entity);
                    if bucket.is_empty() {
                        self.terms.remove(&term);
                    }
                }
            }
        }
    }

    pub fn entries(&self, term: &str) -> Vec<(EntityRef, u32)> {
        self.terms
            .get(term)
            .into_iter()
            .flatten()
            .map(|(id, &freq)| (id.clone(), freq))
            .collect()
    }
}

#[derive(Default)]
pub struct IndexPartition {
    pub ordered: BTreeMap<String, OrderedIndex>,
    pub search: BTreeMap<String, SearchIndex>,
}

#[derive(Default)]
pub struct IndexPages {
    partitions: BTreeMap<(ScopeId, Generation), IndexPartition>,
}

impl IndexPages {
    pub fn partition_mut(&mut self, scope: ScopeId, generation: Generation) -> &mut IndexPartition {
        self.partitions.entry((scope, generation)).or_default()
    }

    /// Bind the snapshot's generation for each scope. Missing partitions are
    /// empty, with no fallback to newer or older data.
    pub fn reader<'a>(
        &'a self,
        generations: &'a BTreeMap<ScopeId, Generation>,
    ) -> impl IndexPageReader + 'a {
        Reader {
            pages: self,
            generations,
        }
    }
}

struct Reader<'a> {
    pages: &'a IndexPages,
    generations: &'a BTreeMap<ScopeId, Generation>,
}

impl Reader<'_> {
    fn partition(&self, scope: &ScopeId) -> Option<&IndexPartition> {
        let generation = self.generations.get(scope)?;
        self.pages.partitions.get(&(scope.clone(), *generation))
    }
}

impl IndexPageReader for Reader<'_> {
    fn read_ordered_entries(
        &self,
        scope: &ScopeId,
        index_name: &str,
        prefix: &[Value],
    ) -> Result<Vec<IndexHit>, KernelError> {
        Ok(self
            .partition(scope)
            .and_then(|p| p.ordered.get(index_name))
            .map(|index| index.entries(prefix))
            .unwrap_or_default())
    }

    fn read_search_postings(
        &self,
        scope: &ScopeId,
        search_name: &str,
        term: &str,
    ) -> Result<Vec<(EntityRef, u32)>, KernelError> {
        Ok(self
            .partition(scope)
            .and_then(|p| p.search.get(search_name))
            .map(|index| index.entries(term))
            .unwrap_or_default())
    }
}
