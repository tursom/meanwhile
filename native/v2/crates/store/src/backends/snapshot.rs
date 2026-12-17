//! A pinned revision header only references immutable CAS rows. Historical
//! reads can therefore release the catalog transaction before following links.
use super::*;
use crate::blocks::Loader;
use crate::{
    AdjEntry, CompTypeId, DeliveryRecord, Direction, Edge, EdgeId, EntityRef, IndexHit, Node,
    NodeId, ScopeId,
};

pub(super) struct ColdSnapshot {
    pub store: PersistentBackend,
    pub root: Block<Root>,
}
impl Loader for Reader<'_> {
    fn load<T: Content>(&mut self, b: &Block<T>) -> Result<Arc<T>> {
        if let Some(body) = &b.body {
            return Ok(body.clone());
        }
        if let Some(body) = self.cache.get(b.hash()) {
            return Ok(body);
        }
        let body = Arc::new(self.read::<T>(b.hash())?);
        self.cache.cache(b.hash(), body.clone());
        Ok(body)
    }
}
impl ColdSnapshot {
    fn read<T>(&self, f: impl FnOnce(&mut Reader) -> Result<T>) -> Result<T> {
        self.store.0.db.transaction(false, |kv| {
            let mut cache = self.store.0.pages.lock().map_err(poisoned)?;
            if cache.len() > 4096 {
                *cache = BlockCache::default();
            }
            f(&mut Reader {
                kv,
                depth: 0,
                cache: &mut cache,
            })
        })
    }
    fn scope(&self, scope: &ScopeId) -> Result<Block<Root>> {
        self.store.0.db.transaction(false, |kv| {
            let mut cache = self.store.0.resolved.lock().map_err(poisoned)?;
            if cache.len() > 4096 {
                *cache = BlockCache::default();
            }
            let mut data = (*self.root).clone();
            data.resolve_scope(
                scope,
                &mut Reader {
                    kv,
                    depth: 0,
                    cache: &mut cache,
                },
            )?;
            Ok(Block::addressed(data, self.root.hash()))
        })
    }
}
impl Snapshot for ColdSnapshot {
    fn revision(&self) -> Revision {
        self.root.revision
    }
    fn locked_packs(&self) -> &[(String, u32, Hash32)] {
        self.root.locked_packs()
    }
    fn bridges(&self) -> &[BridgeSpec] {
        self.root.bridges()
    }
    fn scope_root_hash(&self, scope: &ScopeId) -> Result<Option<Hash32>> {
        self.root.scope_root_hash(scope)
    }
    fn read_node(&self, scope: &ScopeId, id: &NodeId) -> Result<Option<Node>> {
        self.read(|loader| self.root.node_at(scope, id, loader))
    }
    fn read_edge(&self, scope: &ScopeId, id: &EdgeId) -> Result<Option<Edge>> {
        self.read(|loader| self.root.edge_at(scope, id, loader))
    }
    fn scan_adj(
        &self,
        scope: &ScopeId,
        node: &NodeId,
        dir: Direction,
        comp: Option<CompTypeId>,
        page: u32,
    ) -> Result<(Vec<AdjEntry>, bool)> {
        self.scope(scope)?.scan_adj(scope, node, dir, comp, page)
    }
    fn read_ordered_entries(
        &self,
        scope: &ScopeId,
        index: &str,
        prefix: &[Value],
    ) -> Result<Vec<IndexHit>> {
        self.scope(scope)?
            .read_ordered_entries(scope, index, prefix)
    }
    fn read_search_postings(
        &self,
        scope: &ScopeId,
        index: &str,
        term: &str,
    ) -> Result<Vec<(EntityRef, u32)>> {
        self.scope(scope)?.read_search_postings(scope, index, term)
    }
    fn read_inbox(&self, scope: &ScopeId, after: u64, limit: u32) -> Result<Vec<DeliveryRecord>> {
        self.scope(scope)?.read_inbox(scope, after, limit)
    }
    fn read_audit(&self, key: &str) -> Result<Option<Value>> {
        self.read(|reader| {
            let mut data = (*self.root).clone();
            data.resolve_audit(key, reader)?;
            Block::addressed(data, self.root.hash()).read_audit(key)
        })
    }
}
