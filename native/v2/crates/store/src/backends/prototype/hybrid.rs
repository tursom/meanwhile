//! A source owns the only edge body. Incoming summaries and the edge ID map
//! point to its stable node slot, never to a mutable leaf offset or CAS hash.
use super::*;
use crate::pages::PAGE_SIZE;

#[derive(Clone, Serialize, Deserialize)]
pub(super) struct Vertex {
    pub props: Property,
    pub out: List<Owned>,
    pub incoming: List<Reverse>,
}
#[derive(Clone, Serialize, Deserialize)]
pub(super) struct Owned {
    pub edge: Arc<Edge>,
    pub target: u32,
}
#[derive(Clone, Serialize, Deserialize)]
pub(super) struct Reverse {
    pub id: EdgeId,
    pub owner: u32,
    pub generation: Generation,
    pub bits: CompBitset,
}
impl Content for Vertex {
    fn encode(&self, h: &mut Sha256) {
        h.update(b"hybrid.vertex");
        self.props.encode(h);
        self.out.encode(h);
        self.incoming.encode(h);
    }
    links!(props, out, incoming);
}
impl Content for Owned {
    fn encode(&self, h: &mut Sha256) {
        self.edge.encode(h);
        self.target.encode(h);
    }
}
impl Content for Reverse {
    fn encode(&self, h: &mut Sha256) {
        self.id.encode(h);
        self.owner.encode(h);
        self.generation.encode(h);
        self.bits.encode(h);
    }
}
pub(super) trait Row: Content {
    const CLASS: &'static str;
    fn id(&self) -> &EdgeId;
}
impl Row for Owned {
    const CLASS: &'static str = "owned_page";
    fn id(&self) -> &EdgeId {
        &self.edge.id
    }
}
impl Row for Reverse {
    const CLASS: &'static str = "reverse_page";
    fn id(&self) -> &EdgeId {
        &self.id
    }
}

// Ablation: same direct page links as Hybrid, but keep compact summaries in
// both directions and store the edge payload in the global radix array.
impl Row for Compact {
    const CLASS: &'static str = "compact_page";
    fn id(&self) -> &EdgeId {
        &self.id
    }
}
#[derive(Clone, Serialize, Deserialize)]
pub(super) struct Flat {
    pub props: Property,
    pub out: List<Compact>,
    pub incoming: List<Compact>,
}
impl Content for Flat {
    fn encode(&self, h: &mut Sha256) {
        h.update(b"hybrid.control");
        self.props.encode(h);
        self.out.encode(h);
        self.incoming.encode(h);
    }
    links!(props, out, incoming);
}
impl Flat {
    pub fn new(node: Node, out: Vec<Compact>, inc: Vec<Compact>) -> Self {
        Self {
            props: Block::new(Arc::new(node)),
            out: List::new(out),
            incoming: List::new(inc),
        }
    }
    pub fn insert(&mut self, out: bool, row: Compact) -> Result<()> {
        if out {
            self.out.put(row)
        } else {
            self.incoming.put(row)
        }
    }
}
#[derive(Clone, Serialize, Deserialize)]
pub(super) struct Page<T>(Vec<T>);
impl<T: Row> Content for Page<T> {
    fn metric_class(&self) -> &'static str {
        T::CLASS
    }
    fn encode(&self, h: &mut Sha256) {
        h.update(T::CLASS.as_bytes());
        self.0.encode(h);
    }
}
#[derive(Clone, Serialize, Deserialize)]
pub(super) struct Entry<T> {
    len: u8,
    page: Block<Page<T>>,
}
impl<T: Row> Content for Entry<T> {
    fn encode(&self, h: &mut Sha256) {
        self.len.encode(h);
        self.page.encode(h);
    }
    links!(page);
}
type Index<T> = BTreeMap<EdgeId, Entry<T>>;
/// Skip the directory for ordinary nodes. A split only re-keys the two
/// affected pages. No reverse link needs to be updated after a page split.
#[derive(Clone, Serialize, Deserialize)]
pub(super) enum List<T> {
    Single(Block<Page<T>>),
    Paged(Block<Index<T>>),
}
impl<T: Row> Content for List<T> {
    fn encode(&self, h: &mut Sha256) {
        match self {
            Self::Single(p) => {
                0u8.encode(h);
                p.encode(h);
            }
            Self::Paged(d) => {
                1u8.encode(h);
                d.encode(h);
            }
        }
    }
    fn walk<W: Visitor>(&mut self, v: &mut W) -> std::result::Result<(), W::Error> {
        match self {
            Self::Single(p) => p.walk(v),
            Self::Paged(d) => d.walk(v),
        }
    }
    fn share(&self, c: &mut BlockCache) {
        match self {
            Self::Single(p) => p.share(c),
            Self::Paged(d) => d.share(c),
        }
    }
}
fn install<T: Row>(index: &mut Index<T>, rows: Vec<T>) {
    let key = rows[0].id().clone();
    index.insert(
        key,
        Entry {
            len: rows.len() as u8,
            page: Block::new(Page(rows)),
        },
    );
}
impl<T: Row> List<T> {
    fn new(mut rows: Vec<T>) -> Self {
        rows.sort_unstable_by(|a, b| a.id().cmp(b.id()));
        if rows.len() <= PAGE_SIZE {
            return Self::Single(Block::new(Page(rows)));
        }
        let mut index = Index::new();
        let mut iter = rows.into_iter();
        while iter.len() > 0 {
            install(&mut index, iter.by_ref().take(PAGE_SIZE).collect())
        }
        Self::Paged(Block::new(index))
    }
    fn put(&mut self, row: T) -> Result<()> {
        let index = match self {
            Self::Single(p) => {
                let rows = &mut p.edit().0;
                match rows.binary_search_by(|r| r.id().cmp(row.id())) {
                    Ok(i) => rows[i] = row,
                    Err(i) => rows.insert(i, row),
                }
                if rows.len() > PAGE_SIZE {
                    let right = rows.split_off(PAGE_SIZE / 2);
                    let mut index = Index::new();
                    install(&mut index, std::mem::take(rows));
                    install(&mut index, right);
                    *self = Self::Paged(Block::new(index));
                }
                return Ok(());
            }
            Self::Paged(d) => d.edit(),
        };
        let key = index
            .range(..=row.id())
            .next_back()
            .or_else(|| index.first_key_value())
            .ok_or_else(corrupt)?
            .0
            .clone();
        let mut leaf = index.remove(&key).ok_or_else(corrupt)?.page;
        let rows = &mut leaf.edit().0;
        match rows.binary_search_by(|r| r.id().cmp(row.id())) {
            Ok(i) => rows[i] = row,
            Err(i) => rows.insert(i, row),
        }
        if rows.len() > PAGE_SIZE {
            install(index, rows.split_off(PAGE_SIZE / 2));
        }
        install(index, std::mem::take(rows));
        Ok(())
    }
    pub fn find(&self, id: &EdgeId, loader: &mut impl Loader) -> Result<Option<T>> {
        let leaf = match self {
            Self::Single(p) => loader.load(p)?,
            Self::Paged(d) => {
                let index = loader.load(d)?;
                let Some((_, e)) = index.range(..=id).next_back() else {
                    return Ok(None);
                };
                loader.load(&e.page)?
            }
        };
        Ok(leaf
            .0
            .binary_search_by(|r| r.id().cmp(id))
            .ok()
            .map(|i| leaf.0[i].clone()))
    }
    pub fn window(
        &self,
        mut skip: usize,
        count: usize,
        loader: &mut impl Loader,
    ) -> Result<Vec<T>> {
        let mut result = Vec::new();
        match self {
            Self::Single(p) => {
                result.extend(loader.load(p)?.0.iter().skip(skip).take(count).cloned())
            }
            Self::Paged(d) => {
                for e in loader.load(d)?.values() {
                    if skip >= e.len as usize {
                        skip -= e.len as usize;
                        continue;
                    }
                    let leaf = loader.load(&e.page)?;
                    if leaf.0.len() != e.len as usize {
                        return Err(corrupt());
                    }
                    result.extend(leaf.0.iter().skip(skip).take(count - result.len()).cloned());
                    if result.len() == count {
                        break;
                    }
                    skip = 0;
                }
            }
        }
        Ok(result)
    }
}

pub(super) fn build(
    nodes: Vec<Node>,
    edges: Vec<Edge>,
    comp: CompTypeId,
    ordinal: impl Fn(&NodeId) -> Result<u32>,
) -> Result<Table> {
    let mut table = Table::default();
    let mut pairs = vec![(vec![], vec![]); nodes.len()];
    for edge in edges {
        let bits = check_edge(&edge, comp)?;
        let owner = ordinal(&edge.src)?;
        let target = ordinal(&edge.dst)?;
        if table.edge_ids.insert(edge.id.clone(), owner).is_some() {
            return Err(unsupported());
        }
        pairs[target as usize].1.push(Reverse {
            id: edge.id.clone(),
            owner,
            generation: edge.generation,
            bits,
        });
        pairs[owner as usize].0.push(Owned {
            edge: Arc::new(edge),
            target,
        });
    }
    for (n, (out, inc)) in nodes.into_iter().zip(pairs) {
        let id = n.id.clone();
        let idx = table.vertices.push(Vertex {
            props: Block::new(Arc::new(n)),
            out: List::new(out),
            incoming: List::new(inc),
        })?;
        table.node_ids.insert(id, idx);
    }
    Ok(table)
}
impl Table {
    pub(super) fn insert_owned(&mut self, edge: Edge, bits: CompBitset) -> Result<()> {
        let owner = *self.node_ids.get(&edge.src).ok_or_else(unsupported)?;
        let target = *self.node_ids.get(&edge.dst).ok_or_else(unsupported)?;
        if self.edge_ids.insert(edge.id.clone(), owner).is_some() {
            return Err(unsupported());
        }
        let reverse = Reverse {
            id: edge.id.clone(),
            owner,
            generation: edge.generation,
            bits,
        };
        let mut src = self
            .vertices
            .get(owner, &mut Resident)?
            .ok_or_else(corrupt)?;
        src.out.put(Owned {
            edge: Arc::new(edge),
            target,
        })?;
        self.vertices.set(owner, src)?;
        // Reload after setting the owner so a self-loop sees the new out page.
        let mut dst = self
            .vertices
            .get(target, &mut Resident)?
            .ok_or_else(corrupt)?;
        dst.incoming.put(reverse)?;
        self.vertices.set(target, dst)
    }
    pub(super) fn replace_owned(&mut self, owner: u32, edge: Edge) -> Result<()> {
        let mut src = self
            .vertices
            .get(owner, &mut Resident)?
            .ok_or_else(corrupt)?;
        let old = src.out.find(&edge.id, &mut Resident)?.ok_or_else(corrupt)?;
        same_topology(&old.edge, &edge)?;
        src.out.put(Owned {
            edge: Arc::new(edge),
            target: old.target,
        })?;
        self.vertices.set(owner, src)
    }
}
