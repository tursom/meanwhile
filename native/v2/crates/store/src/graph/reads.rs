use super::*;
use crate::blocks::Resident;

impl Root {
    pub fn scope_ids(&self) -> impl Iterator<Item = &ScopeId> {
        self.scopes.keys()
    }
    pub fn nodes_at(
        &self,
        scope: &ScopeId,
        loader: &mut impl Loader,
    ) -> Result<Vec<Arc<Node>>, KernelError> {
        loader.load(&self.scopes[scope])?.nodes.values_at(loader)
    }
    pub fn edges_at(
        &self,
        scope: &ScopeId,
        loader: &mut impl Loader,
    ) -> Result<Vec<Arc<Edge>>, KernelError> {
        loader.load(&self.scopes[scope])?.edges.values_at(loader)
    }
    pub fn visit_scope_with(
        &self,
        scope: &ScopeId,
        nodes: impl Fn(&ScopeId) -> Result<Vec<Arc<Node>>, KernelError>,
        edges: impl Fn(&ScopeId) -> Result<Vec<Arc<Edge>>, KernelError>,
        visit: &mut crate::EntityVisitor<'_>,
    ) -> Result<(), KernelError> {
        if !self.scopes.contains_key(scope) {
            return Ok(());
        }
        let mut nodes = nodes(scope)?;
        nodes.sort_unstable_by(|a, b| a.id.cmp(&b.id));
        for mut node in nodes {
            self.decode_node(&mut node)?;
            let entity = EntityRef::Persistent {
                scope: scope.clone(),
                id: EntityId::Node(node.id.clone()),
            };
            visit(&entity, &node.components, node.generation.0)?;
        }
        let mut edges = edges(scope)?;
        edges.sort_unstable_by(|a, b| a.id.cmp(&b.id));
        for mut edge in edges {
            self.decode_edge(&mut edge)?;
            let entity = EntityRef::Persistent {
                scope: scope.clone(),
                id: EntityId::Edge(edge.id.clone()),
            };
            visit(&entity, &edge.components, edge.generation.0)?;
        }
        Ok(())
    }
    pub fn visit_with(
        &self,
        nodes: impl Fn(&ScopeId) -> Result<Vec<Arc<Node>>, KernelError>,
        edges: impl Fn(&ScopeId) -> Result<Vec<Arc<Edge>>, KernelError>,
        visit: &mut crate::EntityVisitor<'_>,
    ) -> Result<(), KernelError> {
        for scope in self.scope_ids() {
            self.visit_scope_with(scope, &nodes, &edges, visit)?;
        }
        Ok(())
    }
    fn decode_node(&self, node: &mut Arc<Node>) -> Result<(), KernelError> {
        self.meta
            .enums
            .decode(node, |n| &n.components, |n| &mut n.components)
    }
    fn decode_edge(&self, edge: &mut Arc<Edge>) -> Result<(), KernelError> {
        self.meta
            .enums
            .decode(edge, |e| &e.components, |e| &mut e.components)
    }
    pub fn packed_node_at(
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
    pub fn packed_edge_at(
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
    pub fn node_at(
        &self,
        scope: &ScopeId,
        id: &NodeId,
        loader: &mut impl Loader,
    ) -> Result<Option<Arc<Node>>, KernelError> {
        let mut result = self.packed_node_at(scope, id, loader)?;
        if let Some(node) = &mut result {
            self.decode_node(node)?;
        }
        Ok(result)
    }
    pub fn edge_at(
        &self,
        scope: &ScopeId,
        id: &EdgeId,
        loader: &mut impl Loader,
    ) -> Result<Option<Arc<Edge>>, KernelError> {
        let mut result = self.packed_edge_at(scope, id, loader)?;
        if let Some(edge) = &mut result {
            self.decode_edge(edge)?;
        }
        Ok(result)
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
    pub fn search_documents_at(
        &self,
        scope: &ScopeId,
        search_name: &str,
        loader: &mut impl Loader,
    ) -> Result<Vec<(EntityRef, String)>, KernelError> {
        let Some(i) = self.index_at(scope, search_name, loader)? else {
            return Ok(vec![]);
        };
        i.documents_at(scope, loader)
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
    fn enum_codec(&self) -> Option<&crate::EnumCodec> {
        (!self.meta.enums.is_empty()).then_some(&self.meta.enums)
    }
    fn packed_node(&self, scope: &ScopeId, id: &NodeId) -> Result<Option<Arc<Node>>, KernelError> {
        self.packed_node_at(scope, id, &mut Resident)
    }
    fn packed_edge(&self, scope: &ScopeId, id: &EdgeId) -> Result<Option<Arc<Edge>>, KernelError> {
        self.packed_edge_at(scope, id, &mut Resident)
    }
    fn blueprint_lock(&self) -> Option<&crate::BlueprintLock> {
        self.meta.blueprint.as_ref().map(|b| &b.lock)
    }
    fn visit_entities(&self, visit: &mut crate::EntityVisitor<'_>) -> Result<(), KernelError> {
        self.visit_with(
            |scope| self.nodes_at(scope, &mut Resident),
            |scope| self.edges_at(scope, &mut Resident),
            visit,
        )
    }
    fn visit_scope_entities(
        &self,
        scope: &ScopeId,
        visit: &mut crate::EntityVisitor<'_>,
    ) -> Result<(), KernelError> {
        self.visit_scope_with(
            scope,
            |s| self.nodes_at(s, &mut Resident),
            |s| self.edges_at(s, &mut Resident),
            visit,
        )
    }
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
        Ok(self.read_node_arc(scope, id)?.map(Arc::unwrap_or_clone))
    }
    fn read_node_arc(
        &self,
        scope: &ScopeId,
        id: &NodeId,
    ) -> Result<Option<Arc<Node>>, KernelError> {
        self.node_at(scope, id, &mut Resident)
    }
    fn read_edge(&self, scope: &ScopeId, id: &EdgeId) -> Result<Option<Edge>, KernelError> {
        Ok(self.read_edge_arc(scope, id)?.map(Arc::unwrap_or_clone))
    }
    fn read_edge_arc(
        &self,
        scope: &ScopeId,
        id: &EdgeId,
    ) -> Result<Option<Arc<Edge>>, KernelError> {
        self.edge_at(scope, id, &mut Resident)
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
    fn read_search_documents(
        &self,
        scope: &ScopeId,
        search_name: &str,
    ) -> Result<Vec<(EntityRef, String)>, KernelError> {
        self.search_documents_at(scope, search_name, &mut Resident)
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
