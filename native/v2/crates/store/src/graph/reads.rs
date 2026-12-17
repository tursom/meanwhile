use super::*;
use crate::blocks::Resident;

impl Root {
    pub fn node_at(
        &self,
        scope: &ScopeId,
        id: &NodeId,
        loader: &mut impl Loader,
    ) -> Result<Option<Arc<Node>>, KernelError> {
        let Some(s) = self.scopes.get(scope) else {
            return Ok(None);
        };
        loader.load(s)?.nodes.read(id, loader)
    }
    pub fn edge_at(
        &self,
        scope: &ScopeId,
        id: &EdgeId,
        loader: &mut impl Loader,
    ) -> Result<Option<Arc<Edge>>, KernelError> {
        let Some(s) = self.scopes.get(scope) else {
            return Ok(None);
        };
        loader.load(s)?.edges.read(id, loader)
    }
    pub fn audit_at(
        &self,
        key: &str,
        loader: &mut impl Loader,
    ) -> Result<Option<Value>, KernelError> {
        self.audit
            .get(key)
            .map(|v| loader.load(v).map(|v| (*v).clone()))
            .transpose()
    }
    fn index_at(
        &self,
        scope: &ScopeId,
        index: &str,
        loader: &mut impl Loader,
    ) -> Result<Option<Arc<Index>>, KernelError> {
        let Some(s) = self.scopes.get(scope) else {
            return Ok(None);
        };
        loader
            .load(s)?
            .indexes
            .get(index)
            .map(|i| loader.load(i))
            .transpose()
    }
    pub fn ordered_entries_at(
        &self,
        scope: &ScopeId,
        index: &str,
        prefix: &[Value],
        loader: &mut impl Loader,
    ) -> Result<Vec<IndexHit>, KernelError> {
        let Some(i) = self.index_at(scope, index, loader)? else {
            return Ok(vec![]);
        };
        i.ordered_at(scope, prefix, loader)
    }
    pub fn search_postings_at(
        &self,
        scope: &ScopeId,
        index: &str,
        term: &str,
        loader: &mut impl Loader,
    ) -> Result<Vec<(EntityRef, u32)>, KernelError> {
        let Some(i) = self.index_at(scope, index, loader)? else {
            return Ok(vec![]);
        };
        i.postings_at(scope, term, loader)
    }
    pub fn inbox_at(
        &self,
        scope: &ScopeId,
        after: u64,
        limit: u32,
        loader: &mut impl Loader,
    ) -> Result<Vec<DeliveryRecord>, KernelError> {
        let mut rows = vec![];
        if let (Some(s), Some(first), true) =
            (self.scopes.get(scope), after.checked_add(1), limit > 0)
        {
            let s = loader.load(s)?;
            if first <= s.delivered {
                loader.load(&s.inbox)?.visit(Some(&first), loader, |_, v| {
                    rows.push(v.clone());
                    rows.len() < limit as usize
                })?;
            }
        }
        Ok(rows)
    }
}

impl Snapshot for Block<Root> {
    fn revision(&self) -> Revision {
        self.revision
    }
    fn locked_packs(&self) -> &[(String, u32, Hash32)] {
        &self.meta.locks
    }
    fn bridges(&self) -> &[BridgeSpec] {
        &self.meta.bridges
    }
    fn scope_root_hash(&self, scope: &ScopeId) -> Result<Option<Hash32>, KernelError> {
        Ok(self.scopes.get(scope).map(Block::hash))
    }
    fn read_node(&self, scope: &ScopeId, id: &NodeId) -> Result<Option<Node>, KernelError> {
        Ok(self.read_node_arc(scope, id)?.as_deref().cloned())
    }
    fn read_node_arc(
        &self,
        scope: &ScopeId,
        id: &NodeId,
    ) -> Result<Option<Arc<Node>>, KernelError> {
        Ok(self
            .scopes
            .get(scope)
            .and_then(|s| s.nodes.get(id))
            .cloned())
    }
    fn read_edge(&self, scope: &ScopeId, id: &EdgeId) -> Result<Option<Edge>, KernelError> {
        Ok(self.read_edge_arc(scope, id)?.as_deref().cloned())
    }
    fn read_edge_arc(
        &self,
        scope: &ScopeId,
        id: &EdgeId,
    ) -> Result<Option<Arc<Edge>>, KernelError> {
        Ok(self
            .scopes
            .get(scope)
            .and_then(|s| s.edges.get(id))
            .cloned())
    }
    fn scan_adj(
        &self,
        scope: &ScopeId,
        node: &NodeId,
        dir: Direction,
        comp: Option<CompTypeId>,
        page: u32,
    ) -> Result<(Vec<AdjEntry>, bool), KernelError> {
        self.adj_page_at(scope, node, dir, comp, page, &mut Resident)
    }
    fn read_ordered_entries(
        &self,
        scope: &ScopeId,
        index_name: &str,
        prefix: &[Value],
    ) -> Result<Vec<IndexHit>, KernelError> {
        Ok(self
            .scopes
            .get(scope)
            .and_then(|s| s.indexes.get(index_name))
            .map(|i| i.ordered(scope, prefix))
            .unwrap_or_default())
    }
    fn read_search_postings(
        &self,
        scope: &ScopeId,
        search_name: &str,
        term: &str,
    ) -> Result<Vec<(EntityRef, u32)>, KernelError> {
        Ok(self
            .scopes
            .get(scope)
            .and_then(|s| s.indexes.get(search_name))
            .map(|i| i.postings(scope, term))
            .unwrap_or_default())
    }
    fn read_inbox(
        &self,
        scope: &ScopeId,
        after_seq: u64,
        limit: u32,
    ) -> Result<Vec<DeliveryRecord>, KernelError> {
        self.inbox_at(scope, after_seq, limit, &mut Resident)
    }
    fn read_audit(&self, key: &str) -> Result<Option<Value>, KernelError> {
        self.audit_at(key, &mut Resident)
    }
}
