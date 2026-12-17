use super::hybrid::{List, Owned, Reverse};
use super::snapshot::{ColdSnapshot, PagesReader};
use super::*;

// The public Snapshot interface is ID-based. Keep slot translations only for
// one snapshot, including the logical peer needed by the redacting graph view.
#[derive(Clone)]
enum Links {
    Logical(Block<Bucket<AdjEntry>>, Block<Bucket<AdjEntry>>),
    Physical(Block<Bucket<Compact>>, Block<Bucket<Compact>>),
    Hybrid(List<Owned>, List<Reverse>),
    Flat(List<Compact>, List<Compact>),
}
#[derive(Clone)]
enum OwnerHint {
    Body(Arc<Edge>),
    Source(List<Owned>),
}
#[derive(Clone)]
struct Located {
    node: Arc<Node>,
    links: Links,
}
#[derive(Default)]
struct Hints {
    nodes: HashMap<NodeId, Located>,
    edges: HashMap<EdgeId, u32>,
    owners: HashMap<EdgeId, OwnerHint>,
}
struct Pinned {
    head: Header,
    metadata: Block<Root>,
    cold: Option<Arc<ColdSnapshot>>,
    hints: Mutex<Hints>,
}
impl Trial {
    pub fn snapshot(&self) -> Box<dyn Snapshot> {
        Box::new(Pinned {
            head: self.head.clone(),
            metadata: self.metadata.clone(),
            cold: if self.head.table.body.is_none() {
                self.io.clone()
            } else {
                None
            },
            hints: Mutex::default(),
        })
    }
}
struct Source<'a, 'b>(Option<&'a mut PagesReader<'b>>);
impl Loader for Source<'_, '_> {
    fn load<T: Content>(&mut self, block: &Block<T>) -> Result<Arc<T>> {
        match &mut self.0 {
            Some(reader) => reader.load(block),
            None => Resident.load(block),
        }
    }
}
fn physical(table: &Table, idx: u32, loader: &mut impl Loader, layout: Layout) -> Result<Located> {
    if layout == Layout::FlatScatter {
        let v = table.flat.get(idx, loader)?.ok_or_else(corrupt)?;
        return Ok(Located {
            node: (*loader.load(&v.props)?).clone(),
            links: Links::Flat(v.out, v.incoming),
        });
    }
    if layout.is_hybrid() {
        let v = table.vertices.get(idx, loader)?.ok_or_else(corrupt)?;
        return Ok(Located {
            node: (*loader.load(&v.props)?).clone(),
            links: Links::Hybrid(v.out, v.incoming),
        });
    }
    let slot = table.nodes.get(idx, loader)?.ok_or_else(corrupt)?;
    Ok(Located {
        node: (*loader.load(&slot.props)?).clone(),
        links: Links::Physical(slot.outgoing, slot.incoming),
    })
}
fn rows<T: Link>(
    bucket: &Block<Bucket<T>>,
    component: Option<CompTypeId>,
    loader: &mut impl Loader,
) -> Result<Arc<Vec<T>>> {
    let bucket = loader.load(bucket)?;
    let dir = match component {
        None => &bucket.all,
        Some(c) => bucket.by_comp.get(&c).ok_or_else(corrupt)?,
    };
    let dir = loader.load(dir)?;
    let page = loader.load(&dir.rows)?;
    if page.len() != usize::from(dir.count) || page.first().map(Link::id) != dir.first.as_ref() {
        return Err(corrupt());
    }
    Ok(page)
}
impl Pinned {
    fn read<T>(&self, f: impl Fn(&mut Source) -> Result<T>) -> Result<T> {
        match &self.cold {
            Some(io) => io.read(|loader| f(&mut Source(Some(loader)))),
            None => f(&mut Source(None)),
        }
    }
    fn locate(&self, id: &NodeId) -> Result<Option<Located>> {
        if let Some(hit) = self.hints.lock().map_err(poisoned)?.nodes.get(id) {
            return Ok(Some(hit.clone()));
        }
        let located = self.read(|l| {
            let table = l.load(&self.head.table)?;
            match self.head.layout {
                Layout::Slot => Ok(table.inline.read(id, l)?.map(|slot| Located {
                    node: slot.props,
                    links: Links::Logical(slot.outgoing, slot.incoming),
                })),
                Layout::Split => {
                    let Some(slot) = table.split.read(id, l)? else {
                        return Ok(None);
                    };
                    Ok(Some(Located {
                        node: (*l.load(&slot.props)?).clone(),
                        links: Links::Logical(slot.outgoing, slot.incoming),
                    }))
                }
                Layout::Radix
                | Layout::Scatter
                | Layout::ScatterNodes
                | Layout::ScatterEdges
                | Layout::Hybrid
                | Layout::FlatScatter
                | Layout::HybridOrdered => {
                    let Some(idx) = table.node_ids.read(id, l)? else {
                        return Ok(None);
                    };
                    physical(&table, idx, l, self.head.layout).map(Some)
                }
                Layout::Base => Err(unsupported()),
            }
        })?;
        if let Some(ref item) = located {
            if &item.node.id != id {
                return Err(corrupt());
            }
            self.hints
                .lock()
                .map_err(poisoned)?
                .nodes
                .insert(id.clone(), item.clone());
        }
        Ok(located)
    }
    fn expand(&self, entry: &Compact) -> Result<AdjEntry> {
        let peer = self.read(|l| {
            let table = l.load(&self.head.table)?;
            physical(&table, entry.peer, l, self.head.layout)
        })?;
        let id = peer.node.id.clone();
        let mut hints = self.hints.lock().map_err(poisoned)?;
        hints.nodes.insert(id.clone(), peer);
        hints.edges.insert(entry.id.clone(), entry.edge);
        Ok(AdjEntry {
            edge_id: entry.id.clone(),
            peer: id,
            generation: entry.generation,
            comp_bitset: entry.mask,
        })
    }
    fn neighbor(&self, slot: u32) -> Result<Located> {
        self.read(|l| {
            let table = l.load(&self.head.table)?;
            physical(&table, slot, l, self.head.layout)
        })
    }
    fn owned_edge(&self, id: &EdgeId) -> Result<Option<Arc<Edge>>> {
        let hint = self.hints.lock().map_err(poisoned)?.owners.get(id).cloned();
        let body = self.read(|l| {
            let list = match &hint {
                Some(OwnerHint::Body(e)) => return Ok(Some(e.clone())),
                Some(OwnerHint::Source(list)) => list.clone(),
                None => {
                    let table = l.load(&self.head.table)?;
                    let Some(owner) = table.edge_ids.read(id, l)? else {
                        return Ok(None);
                    };
                    table.vertices.get(owner, l)?.ok_or_else(corrupt)?.out
                }
            };
            let row = list.find(id, l)?.ok_or_else(corrupt)?;
            Ok(Some(row.edge))
        })?;
        if body.as_ref().is_some_and(|e| &e.id != id) {
            return Err(corrupt());
        }
        Ok(body)
    }
    fn owned_rows(
        &self,
        node: &NodeId,
        out: &List<Owned>,
        inc: &List<Reverse>,
        dir: Direction,
        page: u32,
    ) -> Result<(Vec<AdjEntry>, bool)> {
        let offset = (page as usize).saturating_mul(64);
        let skip = if dir == Direction::Both { 0 } else { offset };
        let count = (offset - skip).saturating_add(65);
        let mut rows = Vec::new();
        if dir != Direction::Incoming {
            for link in self.read(|l| out.window(skip, count, l))? {
                let peer = self.neighbor(link.target)?;
                if &link.edge.src != node || peer.node.id != link.edge.dst {
                    return Err(corrupt());
                }
                let bits = check_edge(&link.edge, self.head.comp)?;
                rows.push(logical(&link.edge, &peer.node.id, bits));
                let mut hints = self.hints.lock().map_err(poisoned)?;
                hints.nodes.insert(peer.node.id.clone(), peer);
                hints
                    .owners
                    .insert(link.edge.id.clone(), OwnerHint::Body(link.edge));
            }
        }
        if dir != Direction::Outgoing {
            for link in self.read(|l| inc.window(skip, count, l))? {
                let peer = self.neighbor(link.owner)?;
                let Links::Hybrid(source, _) = &peer.links else {
                    return Err(corrupt());
                };
                let mut hints = self.hints.lock().map_err(poisoned)?;
                hints
                    .owners
                    .entry(link.id.clone())
                    .or_insert_with(|| OwnerHint::Source(source.clone()));
                rows.push(AdjEntry {
                    edge_id: link.id,
                    peer: peer.node.id.clone(),
                    generation: link.generation,
                    comp_bitset: link.bits,
                });
                hints.nodes.insert(peer.node.id.clone(), peer);
            }
        }
        if dir == Direction::Both {
            rows.sort_by(|a, b| a.edge_id.cmp(&b.edge_id));
            rows.dedup_by(|a, b| a.edge_id == b.edge_id);
            rows.drain(..offset.min(rows.len()));
        }
        let more = rows.len() > 64;
        rows.truncate(64);
        Ok((rows, more))
    }
}
impl Snapshot for Pinned {
    fn revision(&self) -> Revision {
        self.head.revision
    }
    fn locked_packs(&self) -> &[(String, u32, Hash32)] {
        self.metadata.locked_packs()
    }
    fn bridges(&self) -> &[BridgeSpec] {
        self.metadata.bridges()
    }
    fn scope_root_hash(&self, scope: &ScopeId) -> Result<Option<Hash32>> {
        Ok((scope == &self.head.scope).then(|| self.head.table.hash()))
    }
    fn read_node(&self, scope: &ScopeId, id: &NodeId) -> Result<Option<Node>> {
        Ok(self.read_node_arc(scope, id)?.as_deref().cloned())
    }
    fn read_edge(&self, scope: &ScopeId, id: &EdgeId) -> Result<Option<Edge>> {
        Ok(self.read_edge_arc(scope, id)?.as_deref().cloned())
    }
    fn read_node_arc(&self, scope: &ScopeId, id: &NodeId) -> Result<Option<Arc<Node>>> {
        if scope != &self.head.scope {
            return Ok(None);
        }
        Ok(self.locate(id)?.map(|v| v.node))
    }
    fn read_edge_arc(&self, scope: &ScopeId, id: &EdgeId) -> Result<Option<Arc<Edge>>> {
        if scope != &self.head.scope {
            return Ok(None);
        }
        if self.head.layout.is_hybrid() {
            return self.owned_edge(id);
        }
        let edge = self.read(|l| {
            let table = l.load(&self.head.table)?;
            match self.head.layout {
                Layout::Slot => table.edges.read(id, l),
                Layout::Split => table
                    .split_edges
                    .read(id, l)?
                    .map(|b| l.load(&b).map(|arc| (*arc).clone()))
                    .transpose(),
                Layout::Radix
                | Layout::Scatter
                | Layout::ScatterNodes
                | Layout::ScatterEdges
                | Layout::FlatScatter => {
                    let hint = self.hints.lock().map_err(poisoned)?.edges.get(id).copied();
                    let idx = match hint {
                        Some(i) => i,
                        None => match table.edge_ids.read(id, l)? {
                            Some(i) => i,
                            None => return Ok(None),
                        },
                    };
                    table.edge_rows.get(idx, l)
                }
                Layout::Base | Layout::Hybrid | Layout::HybridOrdered => Err(unsupported()),
            }
        })?;
        if edge.as_ref().is_some_and(|e| &e.id != id) {
            return Err(corrupt());
        }
        Ok(edge)
    }
    fn scan_adj(
        &self,
        scope: &ScopeId,
        id: &NodeId,
        dir: Direction,
        comp: Option<CompTypeId>,
        page: u32,
    ) -> Result<(Vec<AdjEntry>, bool)> {
        if scope != &self.head.scope || comp.is_some_and(|c| c != self.head.comp) {
            return Ok(Default::default());
        }
        let Some(located) = self.locate(id)? else {
            return Ok(Default::default());
        };
        let mut result = vec![];
        for outgoing in [true, false] {
            if (outgoing && dir == Direction::Incoming) || (!outgoing && dir == Direction::Outgoing)
            {
                continue;
            }
            match &located.links {
                Links::Flat(out, inc) => {
                    let list = if outgoing { out } else { inc };
                    let count = (page as usize)
                        .saturating_add(1)
                        .saturating_mul(64)
                        .saturating_add(1);
                    let window = self.read(|l| list.window(0, count, l))?;
                    for entry in &window {
                        result.push(self.expand(entry)?);
                    }
                }
                Links::Hybrid(out, inc) => return self.owned_rows(id, out, inc, dir, page),
                Links::Logical(out, inc) => {
                    let page = self.read(|l| rows(if outgoing { out } else { inc }, comp, l))?;
                    result.extend(page.iter().cloned());
                }
                Links::Physical(out, inc) => {
                    let page = self.read(|l| rows(if outgoing { out } else { inc }, comp, l))?;
                    for entry in page.iter() {
                        result.push(self.expand(entry)?);
                    }
                }
            }
        }
        if dir == Direction::Both {
            result.sort_by(|a, b| a.edge_id.cmp(&b.edge_id));
            result.dedup_by(|a, b| a.edge_id == b.edge_id);
        }
        let offset = (page as usize).saturating_mul(64);
        if offset >= result.len() {
            return Ok(Default::default());
        }
        result.drain(..offset);
        let more = result.len() > 64;
        result.truncate(64);
        Ok((result, more))
    }
    fn read_ordered_entries(&self, _: &ScopeId, _: &str, _: &[Value]) -> Result<Vec<IndexHit>> {
        Err(unsupported())
    }
    fn read_search_postings(&self, _: &ScopeId, _: &str, _: &str) -> Result<Vec<(EntityRef, u32)>> {
        Err(unsupported())
    }
    fn read_inbox(&self, _: &ScopeId, _: u64, _: u32) -> Result<Vec<DeliveryRecord>> {
        Err(unsupported())
    }
    fn read_audit(&self, _: &str) -> Result<Option<Value>> {
        Err(unsupported())
    }
}
