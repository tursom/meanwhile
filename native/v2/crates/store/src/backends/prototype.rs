//! ADJ-06 measurement harness. Only for fresh disposable, single-scope graphs
//! with one indexed component. No config/3 data is opened or modified.
//! All persisted blocks go through the actual CAS writer.
use super::*;
use crate::blocks::{links, Hamt, Loader, Resident};
use crate::{
    AdjEntry, CompBitset, CompTypeId, DeliveryRecord, Direction, Edge, EdgeId, EntityRef,
    Generation, IndexHit, Node, NodeId, ScopeId,
};
use sha2::{Digest, Sha256};
use std::collections::HashMap;
use std::num::NonZeroUsize;

#[path = "prototype/hybrid.rs"]
mod hybrid;
#[path = "prototype/radix.rs"]
mod radix;
use radix::Radix;
#[path = "prototype/reads.rs"]
mod reads;
#[cfg(test)]
#[path = "prototype/tests.rs"]
mod tests;

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub enum Layout {
    Base,
    Slot,
    Split,
    Radix,
    Scatter,
    ScatterNodes,
    ScatterEdges,
    Hybrid,
    HybridOrdered,
    FlatScatter,
}
impl Layout {
    fn is_hybrid(self) -> bool {
        matches!(self, Self::Hybrid | Self::HybridOrdered)
    }
    fn is_radix(self) -> bool {
        matches!(
            self,
            Self::Radix
                | Self::Scatter
                | Self::ScatterNodes
                | Self::ScatterEdges
                | Self::FlatScatter
        )
    }
}

fn unsupported() -> KernelError {
    error(ErrorCode::SchemaInvalid, "unsupported ADJ-06 trial input")
}

// A single leaf is enough for this fixture. Retain the same three physical
// blocks (bucket, directory, ordered entries) and share equal component pages.
#[derive(Clone, Serialize, Deserialize)]
struct Directory<T> {
    first: Option<EdgeId>,
    count: u8,
    rows: Block<Vec<T>>,
}
#[derive(Clone, Serialize, Deserialize)]
struct Bucket<T> {
    all: Block<Directory<T>>,
    by_comp: BTreeMap<CompTypeId, Block<Directory<T>>>,
}
#[derive(Clone, Serialize, Deserialize)]
struct Slot<N, T> {
    props: N,
    outgoing: Block<Bucket<T>>,
    incoming: Block<Bucket<T>>,
}
#[derive(Clone, Serialize, Deserialize)]
struct Compact {
    id: EdgeId,
    edge: u32,
    peer: u32,
    generation: Generation,
    mask: CompBitset,
}
impl Content for Compact {
    fn encode(&self, h: &mut Sha256) {
        h.update(b"adj06.compact");
        self.id.encode(h);
        self.edge.encode(h);
        self.peer.encode(h);
        self.generation.encode(h);
        self.mask.encode(h);
    }
}
impl<T: Content> Content for Directory<T> {
    fn metric_class(&self) -> &'static str {
        "directory"
    }
    fn encode(&self, h: &mut Sha256) {
        h.update(b"adj06.dir");
        if let Some(id) = &self.first {
            id.encode(h)
        }
        self.count.encode(h);
        self.rows.encode(h);
    }
    links!(rows);
}
impl<T: Content> Content for Bucket<T> {
    fn metric_class(&self) -> &'static str {
        "node_adj"
    }
    fn encode(&self, h: &mut Sha256) {
        h.update(b"adj06.adj");
        self.all.encode(h);
        self.by_comp.encode(h);
    }
    links!(all, by_comp);
}
impl<N: Content, T: Content> Content for Slot<N, T> {
    fn encode(&self, h: &mut Sha256) {
        h.update(b"adj06.slot");
        self.props.encode(h);
        self.outgoing.encode(h);
        self.incoming.encode(h);
    }
    links!(props, outgoing, incoming);
}
trait Link: Content {
    fn id(&self) -> &EdgeId;
}
impl Link for Compact {
    fn id(&self) -> &EdgeId {
        &self.id
    }
}
impl Link for AdjEntry {
    fn id(&self) -> &EdgeId {
        &self.edge_id
    }
}
fn bucket<T: Link>(mut rows: Vec<T>, comp: CompTypeId) -> Result<Block<Bucket<T>>> {
    if rows.len() > 64 {
        return Err(unsupported());
    }
    rows.sort_unstable_by(|a, b| a.id().cmp(b.id()));
    let all = Block::new(Directory {
        first: rows.first().map(|r| r.id().clone()),
        count: rows.len() as u8,
        rows: Block::new(rows),
    });
    Ok(Block::new(Bucket {
        by_comp: [(comp, all.clone())].into(),
        all,
    }))
}
fn extend<T: Link>(b: &mut Block<Bucket<T>>, link: T, comp: CompTypeId) -> Result<()> {
    let mut rows = (*b.all.rows).clone();
    rows.push(link);
    *b = bucket(rows, comp)?;
    Ok(())
}

type Property = Block<Arc<Node>>;
type Physical = Slot<Property, Compact>;
#[derive(Clone, Default, Serialize, Deserialize)]
struct Table {
    inline: Hamt<NodeId, Slot<Arc<Node>, AdjEntry>>,
    edges: Hamt<EdgeId, Arc<Edge>>,
    split: Hamt<NodeId, Slot<Property, AdjEntry>>,
    split_edges: Hamt<EdgeId, Block<Arc<Edge>>>,
    node_ids: Hamt<NodeId, u32>,
    edge_ids: Hamt<EdgeId, u32>,
    nodes: Radix<Physical>,
    edge_rows: Radix<Arc<Edge>>,
    vertices: Radix<hybrid::Vertex>,
    flat: Radix<hybrid::Flat>,
}
impl Content for Table {
    fn metric_class(&self) -> &'static str {
        "scope"
    }
    fn encode(&self, h: &mut Sha256) {
        h.update(b"adj06.scope");
        self.inline.encode(h);
        self.edges.encode(h);
        self.split.encode(h);
        self.split_edges.encode(h);
        self.node_ids.encode(h);
        self.edge_ids.encode(h);
        self.nodes.encode(h);
        self.edge_rows.encode(h);
        self.vertices.encode(h);
        self.flat.encode(h);
    }
    links!(
        inline,
        edges,
        split,
        split_edges,
        node_ids,
        edge_ids,
        nodes,
        edge_rows,
        vertices,
        flat
    );
}

#[derive(Clone, Serialize, Deserialize)]
struct Header {
    layout: Layout,
    scope: ScopeId,
    comp: CompTypeId,
    revision: Revision,
    table: Block<Table>,
}
const MARKER: &[u8] = b"config/adj06-experiment-3";

pub struct Trial {
    head: Header,
    metadata: Block<Root>,
    io: Option<Arc<snapshot::ColdSnapshot>>,
}

// Permute node and edge insertion order, never IDs or logical connectivity.
fn shuffle<T>(v: &mut [T], mut seed: u64) {
    for i in (1..v.len()).rev() {
        seed ^= seed << 13;
        seed ^= seed >> 7;
        seed ^= seed << 17;
        v.swap(i, (seed % (i + 1) as u64) as usize);
    }
}
fn check_edge(edge: &Edge, comp: CompTypeId) -> Result<CompBitset> {
    if edge.components.len() != 1 || !edge.components.contains_key(&comp) {
        return Err(unsupported());
    }
    let mut mask = CompBitset::default();
    mask.insert(comp);
    Ok(mask)
}
fn logical(e: &Edge, peer: &NodeId, mask: CompBitset) -> AdjEntry {
    AdjEntry {
        edge_id: e.id.clone(),
        peer: peer.clone(),
        generation: e.generation,
        comp_bitset: mask,
    }
}
fn compact(e: &Edge, edge: u32, peer: u32, mask: CompBitset) -> Compact {
    Compact {
        id: e.id.clone(),
        generation: e.generation,
        peer,
        edge,
        mask,
    }
}

impl Table {
    fn build(
        layout: Layout,
        mut nodes: Vec<Node>,
        mut edges: Vec<Edge>,
        comp: CompTypeId,
    ) -> Result<Self> {
        if layout == Layout::Base
            || nodes.len() > u32::MAX as usize
            || edges.len() > u32::MAX as usize
        {
            return Err(unsupported());
        }
        if matches!(
            layout,
            Layout::Scatter | Layout::ScatterNodes | Layout::Hybrid | Layout::FlatScatter
        ) {
            shuffle(&mut nodes, 0xA06);
        }
        if matches!(
            layout,
            Layout::Scatter | Layout::ScatterEdges | Layout::Hybrid | Layout::FlatScatter
        ) {
            shuffle(&mut edges, 0xB07);
        }
        let mut table = Self::default();
        let ids: HashMap<_, _> = nodes
            .iter()
            .enumerate()
            .map(|(i, n)| (n.id.clone(), i as u32))
            .collect();
        if ids.len() != nodes.len() {
            return Err(unsupported());
        }
        let ordinal = |id: &NodeId| ids.get(id).copied().ok_or_else(unsupported);
        if layout.is_hybrid() {
            return hybrid::build(nodes, edges, comp, ordinal);
        }
        if layout.is_radix() {
            let mut pairs = vec![(vec![], vec![]); nodes.len()];
            for e in edges {
                let bits = check_edge(&e, comp)?;
                let (a, b) = (ordinal(&e.src)?, ordinal(&e.dst)?);
                let e = Arc::new(e);
                let index = table.edge_rows.push(e.clone())?;
                if table.edge_ids.insert(e.id.clone(), index).is_some() {
                    return Err(unsupported());
                }
                pairs[a as usize].0.push(compact(&e, index, b, bits));
                pairs[b as usize].1.push(compact(&e, index, a, bits));
            }
            for (node, (out, inc)) in nodes.into_iter().zip(pairs) {
                let id = node.id.clone();
                if layout == Layout::FlatScatter {
                    let idx = table.flat.push(hybrid::Flat::new(node, out, inc))?;
                    table.node_ids.insert(id, idx);
                    continue;
                }
                let idx = table.nodes.push(Slot {
                    props: Block::new(Arc::new(node)),
                    outgoing: bucket(out, comp)?,
                    incoming: bucket(inc, comp)?,
                })?;
                table.node_ids.insert(id, idx);
            }
        } else {
            let mut pairs = vec![(vec![], vec![]); nodes.len()];
            for e in edges {
                let bits = check_edge(&e, comp)?;
                pairs[ordinal(&e.src)? as usize]
                    .0
                    .push(logical(&e, &e.dst, bits));
                pairs[ordinal(&e.dst)? as usize]
                    .1
                    .push(logical(&e, &e.src, bits));
                let duplicate = if layout == Layout::Slot {
                    table.edges.insert(e.id.clone(), Arc::new(e)).is_some()
                } else {
                    table
                        .split_edges
                        .insert(e.id.clone(), Block::new(Arc::new(e)))
                        .is_some()
                };
                if duplicate {
                    return Err(unsupported());
                }
            }
            for (node, (out, inc)) in nodes.into_iter().zip(pairs) {
                let (outgoing, incoming) = (bucket(out, comp)?, bucket(inc, comp)?);
                let id = node.id.clone();
                let props = Arc::new(node);
                if layout == Layout::Slot {
                    table.inline.insert(
                        id,
                        Slot {
                            props,
                            outgoing,
                            incoming,
                        },
                    );
                } else {
                    table.split.insert(
                        id,
                        Slot {
                            props: Block::new(props),
                            outgoing,
                            incoming,
                        },
                    );
                }
            }
        }
        Ok(table)
    }
    fn append(&mut self, layout: Layout, comp: CompTypeId, e: Edge) -> Result<()> {
        let bits = check_edge(&e, comp)?;
        if layout.is_hybrid() {
            return self.insert_owned(e, bits);
        }
        if layout.is_radix() {
            let a = *self.node_ids.get(&e.src).ok_or_else(unsupported)?;
            let b = *self.node_ids.get(&e.dst).ok_or_else(unsupported)?;
            let e = Arc::new(e);
            let idx = self.edge_rows.push(e.clone())?;
            if self.edge_ids.insert(e.id.clone(), idx).is_some() {
                return Err(unsupported());
            }
            for (at, peer, out) in [(a, b, true), (b, a, false)] {
                if layout == Layout::FlatScatter {
                    let mut v = self.flat.get(at, &mut Resident)?.ok_or_else(corrupt)?;
                    v.insert(out, compact(&e, idx, peer, bits))?;
                    self.flat.set(at, v)?;
                    continue;
                }
                let mut slot = self.nodes.get(at, &mut Resident)?.ok_or_else(corrupt)?;
                extend(
                    if out {
                        &mut slot.outgoing
                    } else {
                        &mut slot.incoming
                    },
                    compact(&e, idx, peer, bits),
                    comp,
                )?;
                self.nodes.set(at, slot)?;
            }
            return Ok(());
        }
        fn attach<N: Content>(
            nodes: &mut Hamt<NodeId, Slot<N, AdjEntry>>,
            e: &Edge,
            bits: CompBitset,
            comp: CompTypeId,
        ) -> Result<()> {
            for (at, peer, out) in [(&e.src, &e.dst, true), (&e.dst, &e.src, false)] {
                let mut slot = nodes.get(at).cloned().ok_or_else(unsupported)?;
                extend(
                    if out {
                        &mut slot.outgoing
                    } else {
                        &mut slot.incoming
                    },
                    logical(e, peer, bits),
                    comp,
                )?;
                nodes.insert(at.clone(), slot);
            }
            Ok(())
        }
        let duplicate = if layout == Layout::Slot {
            attach(&mut self.inline, &e, bits, comp)?;
            self.edges.insert(e.id.clone(), Arc::new(e)).is_some()
        } else {
            attach(&mut self.split, &e, bits, comp)?;
            self.split_edges
                .insert(e.id.clone(), Block::new(Arc::new(e)))
                .is_some()
        };
        if duplicate {
            return Err(unsupported());
        }
        Ok(())
    }
}

impl Trial {
    fn host(
        db: Db,
        metadata: &Block<Root>,
        capacity: Option<NonZeroUsize>,
    ) -> Arc<snapshot::ColdSnapshot> {
        let pages = capacity.map_or_else(BlockCache::bounded, |n| {
            BlockCache::with_generation_size(n.get())
        });
        let store = PersistentBackend(
            Arc::new(Shared {
                db,
                pid: std::process::id(),
                initial: (**metadata).clone(),
                cache: Mutex::new(None),
                pages: Mutex::new(ReadCache::benchmark(pages)),
            }),
            None,
        );
        Arc::new(snapshot::ColdSnapshot {
            store,
            root: metadata.clone(),
        })
    }
    pub fn build(
        layout: Layout,
        uri: &str,
        packs: &CompiledPackSet,
        scope: ScopeId,
        nodes: Vec<Node>,
        edges: Vec<Edge>,
        comp: CompTypeId,
    ) -> Result<Self> {
        let metadata = Block::new(Root::initial(packs, vec![]));
        let io = if uri.starts_with("memory:") {
            None
        } else {
            if Path::new(uri.split_once(':').ok_or_else(unsupported)?.1).exists() {
                return Err(unsupported());
            }
            Some(Self::host(Db::open(uri)?, &metadata, None))
        };
        let table = Block::new(Table::build(layout, nodes, edges, comp)?);
        let mut trial = Self {
            head: Header {
                layout,
                scope,
                comp,
                revision: Revision(1),
                table,
            },
            metadata,
            io,
        };
        trial.publish()?;
        Ok(trial)
    }
    fn publish(&mut self) -> Result<()> {
        self.head.table.seal(&mut BlockCache::bounded());
        if let Some(io) = &self.io {
            io.store.0.db.transaction(true, |kv| {
                if self.head.revision == Revision(1) {
                    kv.scan(b"", &mut |_, _| Err(unsupported()))?;
                    kv.put(MARKER, &encode(&self.metadata.metadata())?)?;
                }
                self.head.table.walk(&mut Writer {
                    kv,
                    added: BTreeSet::new(),
                    strings: vec![],
                })?;
                let bytes = encode(&self.head)?;
                kv.put(&key(b'r', &self.head.revision.0.to_be_bytes()), &bytes)?;
                kv.put(HEAD, &bytes)
            })?;
        }
        Ok(())
    }
    fn update(
        &mut self,
        change: impl FnOnce(&mut Table, Layout, CompTypeId) -> Result<()>,
    ) -> Result<()> {
        if self.head.table.body.is_none() {
            return Err(unsupported());
        }
        let mut next = Self {
            head: self.head.clone(),
            metadata: self.metadata.clone(),
            io: self.io.clone(),
        };
        change(next.head.table.edit(), next.head.layout, next.head.comp)?;
        next.head.revision.0 += 1;
        next.publish()?;
        self.head = next.head;
        Ok(())
    }
    pub fn append(&mut self, edge: Edge) -> Result<()> {
        self.update(|table, layout, comp| table.append(layout, comp, edge))
    }
    /// Replace fields without changing topology, generation or membership.
    pub fn replace(&mut self, edge: Edge) -> Result<()> {
        self.update(|table, layout, comp| {
            check_edge(&edge, comp)?;
            let idx = *table.edge_ids.get(&edge.id).ok_or_else(unsupported)?;
            if layout.is_hybrid() {
                return table.replace_owned(idx, edge);
            }
            let old = table
                .edge_rows
                .get(idx, &mut Resident)?
                .ok_or_else(corrupt)?;
            same_topology(&old, &edge)?;
            table.edge_rows.set(idx, Arc::new(edge))
        })
    }
    pub fn reopen(
        uri: &str,
        packs: &CompiledPackSet,
        cache_generation: Option<NonZeroUsize>,
    ) -> Result<Self> {
        if !Path::new(uri.split_once(':').ok_or_else(unsupported)?.1).exists() {
            return Err(unsupported());
        }
        let metadata = Block::new(Root::initial(packs, vec![]));
        let db = Db::open(uri)?;
        let head = db.transaction(false, |kv| {
            if kv.get(MARKER)? != Some(encode(&metadata.metadata())?) {
                return Err(unsupported());
            }
            decode(&kv.get(HEAD)?.ok_or_else(corrupt)?)
        })?;
        let io = Some(Self::host(db, &metadata, cache_generation));
        Ok(Self { head, metadata, io })
    }
}

fn same_topology(old: &Edge, new: &Edge) -> Result<()> {
    if old.src != new.src
        || old.dst != new.dst
        || old.generation != new.generation
        || old.id != new.id
        || old.components.keys().ne(new.components.keys())
    {
        return Err(unsupported());
    }
    Ok(())
}
