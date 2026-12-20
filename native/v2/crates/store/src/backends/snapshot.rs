//! Pinned headers reference immutable rows. Try the whole read from resident
//! pages before starting a transaction. Never hold the cache lock while waiting
//! to enter a DB transaction (the miss path takes those locks in reverse order).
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

pub(super) struct PagesReader<'a> {
    kv: Option<&'a dyn Kv>,
    cache: &'a mut ReadCache,
    missed: bool,
}
impl Loader for PagesReader<'_> {
    fn load<T: Content>(&mut self, b: &Block<T>) -> Result<Arc<T>> {
        if let Some(body) = &b.body {
            return Ok(body.clone());
        }
        if let Some(body) = self.cache.get(b.hash()) {
            #[cfg(feature = "graph-metrics")]
            crate::metrics::detail(|p| p.cache_hits += 1);
            #[cfg(feature = "graph-metrics")]
            crate::cache_trace::access(b.hash(), &*body, None);
            return Ok(body);
        }
        let Some(kv) = self.kv else {
            self.missed = true;
            return Err(error(ErrorCode::InternalError, "page not resident"));
        };
        #[cfg(feature = "graph-metrics")]
        let start = crate::cache_trace::begin_load();
        let body = Arc::new(Reader::read::<T>(kv, b.hash())?);
        #[cfg(feature = "graph-metrics")]
        crate::cache_trace::access(b.hash(), &*body, start);
        self.cache.cache(b.hash(), body.clone());
        Ok(body)
    }
}
impl ColdSnapshot {
    pub(super) fn read<T>(&self, f: impl Fn(&mut PagesReader) -> Result<T>) -> Result<T> {
        self.store.check_process()?;
        #[cfg(feature = "graph-metrics")]
        let mark = crate::cache_trace::begin_path();
        {
            let mut cache = self.store.0.pages.lock().map_err(poisoned)?;
            let mut reader = PagesReader {
                kv: None,
                cache: &mut cache,
                missed: false,
            };
            let result = f(&mut reader);
            if !reader.missed {
                return result;
            }
        }
        #[cfg(feature = "graph-metrics")]
        crate::cache_trace::retry(mark);
        self.store.0.db.transaction(false, |kv| {
            let mut cache = self.store.0.pages.lock().map_err(poisoned)?;
            f(&mut PagesReader {
                kv: Some(kv),
                cache: &mut cache,
                missed: false,
            })
        })
    }
}
impl Snapshot for ColdSnapshot {
    fn enum_codec(&self) -> Option<&crate::EnumCodec> {
        self.root.enum_codec()
    }
    fn packed_node(&self, scope: &ScopeId, id: &NodeId) -> Result<Option<Arc<Node>>> {
        self.read(|l| self.root.packed_node_at(scope, id, l))
    }
    fn packed_edge(&self, scope: &ScopeId, id: &EdgeId) -> Result<Option<Arc<Edge>>> {
        self.read(|l| self.root.packed_edge_at(scope, id, l))
    }
    fn blueprint_lock(&self) -> Option<&crate::BlueprintLock> {
        self.root.blueprint_lock()
    }
    fn visit_entities(&self, visit: &mut crate::EntityVisitor<'_>) -> Result<()> {
        self.root.visit_with(
            |scope| self.read(|l| self.root.nodes_at(scope, l)),
            |scope| self.read(|l| self.root.edges_at(scope, l)),
            visit,
        )
    }
    fn visit_scope_entities(
        &self,
        scope: &ScopeId,
        visit: &mut crate::EntityVisitor<'_>,
    ) -> Result<()> {
        self.root.visit_scope_with(
            scope,
            |s| self.read(|l| self.root.nodes_at(s, l)),
            |s| self.read(|l| self.root.edges_at(s, l)),
            visit,
        )
    }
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
        Ok(self.read_node_arc(scope, id)?.map(Arc::unwrap_or_clone))
    }
    fn read_node_arc(&self, scope: &ScopeId, id: &NodeId) -> Result<Option<Arc<Node>>> {
        self.read(|l| self.root.node_at(scope, id, l))
    }
    fn read_edge(&self, scope: &ScopeId, id: &EdgeId) -> Result<Option<Edge>> {
        Ok(self.read_edge_arc(scope, id)?.map(Arc::unwrap_or_clone))
    }
    fn read_edge_arc(&self, scope: &ScopeId, id: &EdgeId) -> Result<Option<Arc<Edge>>> {
        self.read(|l| self.root.edge_at(scope, id, l))
    }
    fn scan_adj(
        &self,
        scope: &ScopeId,
        node: &NodeId,
        dir: Direction,
        comp: Option<CompTypeId>,
        page: u32,
    ) -> Result<(Vec<AdjEntry>, bool)> {
        self.read(|l| self.root.adj_page_at(scope, node, dir, comp, page, l))
    }
    fn read_ordered_entries(
        &self,
        scope: &ScopeId,
        index: &str,
        prefix: &[Value],
    ) -> Result<Vec<IndexHit>> {
        self.read(|l| self.root.ordered_entries_at(scope, index, prefix, l))
    }
    fn read_search_documents(
        &self,
        scope: &ScopeId,
        search_name: &str,
    ) -> Result<Vec<(EntityRef, String)>> {
        self.read(|l| self.root.search_documents_at(scope, search_name, l))
    }
    fn read_inbox(&self, scope: &ScopeId, after: u64, limit: u32) -> Result<Vec<DeliveryRecord>> {
        self.read(|l| self.root.inbox_at(scope, after, limit, l))
    }
    fn read_audit(&self, key: &str) -> Result<Option<Value>> {
        self.read(|l| self.root.audit_at(key, l))
    }
}
