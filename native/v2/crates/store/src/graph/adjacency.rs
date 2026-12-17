//! Each node and each bucket directory is an independent CAS block. Counts
//! in the directory permit seeking a logical page without fetching earlier leaves.
use super::*;

pub(super) type Buckets = Hamt<NodeId, Block<NodeAdj>>;
type PagePosition = (Arc<Vec<AdjEntry>>, usize);
#[derive(Clone, Default, Serialize, Deserialize)]
pub(super) struct NodeAdj {
    all: Block<Directory>,
    by_comp: BTreeMap<CompTypeId, Block<Directory>>,
}
#[derive(Clone, Default, Serialize, Deserialize)]
struct Directory {
    // Ordinary buckets require only one directory read. Once promoted, the
    // inline table stays empty and edits detach just one group of <=64 leaves.
    inline: Leaves,
    groups: BTreeMap<EdgeId, Group>,
}
#[derive(Clone, Serialize, Deserialize)]
struct Group {
    count: u32,
    leaves: Block<Leaves>,
}
#[derive(Clone, Default, Serialize, Deserialize)]
struct Leaves(BTreeMap<EdgeId, Leaf>);
#[derive(Clone, Serialize, Deserialize)]
struct Leaf {
    count: u8,
    entries: Block<Vec<AdjEntry>>,
}
impl Content for NodeAdj {
    #[cfg(feature = "graph-metrics")]
    fn metric_class(&self) -> &'static str {
        "node_adj"
    }
    fn encode(&self, h: &mut Sha256) {
        self.all.encode(h);
        self.by_comp.encode(h);
    }
    links!(all, by_comp);
}
impl Content for Directory {
    #[cfg(feature = "graph-metrics")]
    fn metric_class(&self) -> &'static str {
        "directory"
    }
    fn encode(&self, h: &mut Sha256) {
        self.inline.encode(h);
        self.groups.encode(h);
    }
    links!(inline, groups);
}
impl Content for Group {
    fn encode(&self, h: &mut Sha256) {
        self.count.encode(h);
        self.leaves.encode(h);
    }
    links!(leaves);
}
impl Content for Leaves {
    #[cfg(feature = "graph-metrics")]
    fn metric_class(&self) -> &'static str {
        "directory_group"
    }
    fn encode(&self, h: &mut Sha256) {
        self.0.encode(h);
    }
    links!(0);
}
impl Content for Leaf {
    fn encode(&self, h: &mut Sha256) {
        self.count.encode(h);
        self.entries.encode(h);
    }
    links!(entries);
}

impl Directory {
    fn is_empty(&self) -> bool {
        self.inline.0.is_empty() && self.groups.is_empty()
    }

    fn add_group(&mut self, leaves: Leaves) {
        if let Some((first, _)) = leaves.0.first_key_value() {
            let count = leaves.0.values().map(|leaf| u32::from(leaf.count)).sum();
            self.groups.insert(
                first.clone(),
                Group {
                    count,
                    leaves: Block::new(leaves),
                },
            );
        }
    }

    fn update(
        &mut self,
        entry: &AdjEntry,
        add: bool,
        loader: &mut impl Loader,
    ) -> Result<(), KernelError> {
        let mut group = if let Some((key, _)) = self
            .groups
            .range(..=&entry.edge_id)
            .next_back()
            .or_else(|| self.groups.first_key_value())
        {
            let key = key.clone();
            let mut group = self.groups.remove(&key).unwrap();
            group.leaves.fetch(loader)?;
            let leaves = group.leaves.edit();
            leaves.update(entry, add, loader)?;
            std::mem::take(leaves)
        } else {
            self.inline.update(entry, add, loader)?;
            if self.inline.0.len() <= PAGE_SIZE {
                return Ok(());
            }
            std::mem::take(&mut self.inline)
        };
        if group.0.len() > PAGE_SIZE {
            let middle = group.0.keys().nth(PAGE_SIZE / 2).unwrap().clone();
            self.add_group(Leaves(group.0.split_off(&middle)));
        }
        self.add_group(group);
        Ok(())
    }

    fn seek(
        &self,
        mut offset: usize,
        loader: &mut impl Loader,
    ) -> Result<Option<PagePosition>, KernelError> {
        if self.groups.is_empty() {
            return self.inline.seek(offset, loader);
        }
        for group in self.groups.values() {
            if offset < group.count as usize {
                return loader.load(&group.leaves)?.seek(offset, loader);
            }
            offset -= group.count as usize;
        }
        Ok(None)
    }
}
impl Leaves {
    fn seek(
        &self,
        mut offset: usize,
        loader: &mut impl Loader,
    ) -> Result<Option<PagePosition>, KernelError> {
        for leaf in self.0.values() {
            if offset < leaf.count as usize {
                let rows = loader.load(&leaf.entries)?;
                if rows.len() != leaf.count as usize {
                    return Err(KernelError::new(
                        ErrorCode::StorageCorrupt,
                        "invalid adjacency page count",
                    ));
                }
                return Ok(Some((rows, offset)));
            }
            offset -= leaf.count as usize;
        }
        Ok(None)
    }
    fn insert_leaf(&mut self, entries: Block<Vec<AdjEntry>>) {
        if let Some(first) = entries.first() {
            self.0.insert(
                first.edge_id.clone(),
                Leaf {
                    count: entries.len() as u8,
                    entries,
                },
            );
        }
    }
    fn update(
        &mut self,
        entry: &AdjEntry,
        add: bool,
        loader: &mut impl Loader,
    ) -> Result<(), KernelError> {
        let start = self
            .0
            .range(..=&entry.edge_id)
            .next_back()
            .or_else(|| self.0.first_key_value())
            .map(|(k, _)| k.clone());
        let mut leaf = start
            .and_then(|k| self.0.remove(&k))
            .map(|l| l.entries)
            .unwrap_or_default();
        leaf.fetch(loader)?;
        let rows = leaf.edit();
        match (
            rows.binary_search_by(|row| row.edge_id.cmp(&entry.edge_id)),
            add,
        ) {
            (Ok(i), true) => rows[i] = entry.clone(),
            (Ok(i), false) => {
                rows.remove(i);
            }
            (Err(i), true) => rows.insert(i, entry.clone()),
            (Err(_), false) => (),
        }
        if rows.len() > PAGE_SIZE {
            self.insert_leaf(Block::new(rows.split_off(PAGE_SIZE / 2)));
        }
        self.insert_leaf(leaf);
        Ok(())
    }
}

impl Scope {
    pub(super) fn adjacency(
        &mut self,
        edge: &Edge,
        meta: &Metadata,
        add: bool,
        loader: &mut impl Loader,
    ) -> Result<(), KernelError> {
        let bits = component_mask(edge);
        for (adj, node, peer) in [
            (&mut self.adj_out, &edge.src, &edge.dst),
            (&mut self.adj_in, &edge.dst, &edge.src),
        ] {
            let entry = AdjEntry {
                edge_id: edge.id.clone(),
                peer: peer.clone(),
                generation: edge.generation,
                comp_bitset: bits,
            };
            adj.resolve_key(node, false, loader)?;
            let buckets = adj.entry(node);
            buckets.fetch(loader)?;
            let buckets = buckets.edit();
            buckets.all.fetch(loader)?;
            buckets.all.edit().update(&entry, add, loader)?;
            for &c in edge
                .components
                .keys()
                .filter(|c| meta.schemas.get(c).is_some_and(|s| s.edge_index))
            {
                let dir = buckets.by_comp.entry(c).or_default();
                dir.fetch(loader)?;
                let dir = dir.edit();
                dir.update(&entry, add, loader)?;
                if dir.is_empty() {
                    buckets.by_comp.remove(&c);
                }
            }
            if buckets.all.is_empty() {
                adj.resolve_key(node, true, loader)?;
                adj.remove(node);
            }
        }
        Ok(())
    }
}

struct Cursor<'a> {
    directory: &'a Directory,
    next: usize,
    entries: Arc<Vec<AdjEntry>>,
    pos: usize,
}
impl<'a> Cursor<'a> {
    fn new(directory: &'a Directory, skip: usize) -> Self {
        Self {
            directory,
            next: skip,
            entries: Arc::default(),
            pos: 0,
        }
    }
    fn peek(&mut self, loader: &mut impl Loader) -> Result<Option<&AdjEntry>, KernelError> {
        if self.pos >= self.entries.len() {
            let Some((rows, pos)) = self.directory.seek(self.next, loader)? else {
                return Ok(None);
            };
            self.next += rows.len() - pos;
            self.entries = rows;
            self.pos = pos;
        }
        Ok(self.entries.get(self.pos))
    }
}

impl Root {
    pub fn adj_page_at(
        &self,
        scope: &ScopeId,
        node: &NodeId,
        dir: Direction,
        comp: Option<CompTypeId>,
        page: u32,
        loader: &mut impl Loader,
    ) -> Result<(Vec<AdjEntry>, bool), KernelError> {
        let Some(s) = self.scopes.get(scope) else {
            return Ok(Default::default());
        };
        let s = loader.load(s)?;
        let mut sources = vec![];
        for (adj, include) in [
            (&s.adj_out, dir != Direction::Incoming),
            (&s.adj_in, dir != Direction::Outgoing),
        ] {
            if !include {
                continue;
            }
            let Some(address) = adj.read(node, loader)? else {
                continue;
            };
            let buckets = loader.load(&address)?;
            let bucket = match comp {
                Some(c) => buckets.by_comp.get(&c),
                None => Some(&buckets.all),
            };
            if let Some(bucket) = bucket {
                sources.push(loader.load(bucket)?);
            }
        }
        let Some(first) = sources.first() else {
            return Ok(Default::default());
        };
        let mut skip = (page as usize).saturating_mul(PAGE_SIZE);
        let mut a = Cursor::new(
            first,
            if sources.len() == 1 {
                std::mem::take(&mut skip)
            } else {
                0
            },
        );
        let mut b = sources.get(1).map(|d| Cursor::new(d, 0));
        let mut rows = vec![];
        // Both directions share self-loops. Deduplicate before counting the
        // offset; never deduplicate parallel edges by peer.
        loop {
            let left = a.peek(loader)?;
            let right = match &mut b {
                Some(b) => b.peek(loader)?,
                None => None,
            };
            let (entry, take_a, take_b) = match (left, right) {
                (None, None) => break,
                (Some(x), None) => (x, true, false),
                (None, Some(y)) => (y, false, true),
                (Some(x), Some(y)) if x.edge_id <= y.edge_id => (x, true, x.edge_id == y.edge_id),
                (_, Some(y)) => (y, false, true),
            };
            if skip > 0 {
                skip -= 1;
            } else if rows.len() == PAGE_SIZE {
                return Ok((rows, true));
            } else {
                rows.push(entry.clone());
            }
            if take_a {
                a.pos += 1;
            }
            if take_b {
                if let Some(b) = &mut b {
                    b.pos += 1;
                }
            }
        }
        Ok((rows, false))
    }
}
