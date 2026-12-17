//! Dense, append-only slot allocation for the ADJ-06 experiment. The low six
//! bits address a leaf entry. Each higher group selects one child block.
#![cfg(feature = "graph-metrics")]

use crate::blocks::{links, Block, BlockCache, Content, Loader, Visitor};
use crate::KernelError;
use meanwhile_model::ErrorCode;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};

const BITS: u32 = 6;
const WIDTH: usize = 1 << BITS;

#[derive(Clone, Serialize, Deserialize)]
pub(super) struct Radix<T> {
    // The full array has 2^32 entries, including slot u32::MAX.
    len: u64,
    root: Block<Page<T>>,
}

#[derive(Clone, Serialize, Deserialize)]
enum Page<T> {
    Leaf(Vec<T>),
    Branch(Vec<Block<Page<T>>>),
}

impl<T: Content> Default for Radix<T> {
    fn default() -> Self {
        Self {
            len: 0,
            root: Block::new(Page::Leaf(Vec::new())),
        }
    }
}

impl<T: Content> Content for Radix<T> {
    fn encode(&self, h: &mut Sha256) {
        h.update(b"radix64/root\0");
        self.len.encode(h);
        self.root.encode(h);
    }
    links!(root);
}

impl<T: Content> Content for Page<T> {
    fn metric_class(&self) -> &'static str {
        match self {
            Self::Leaf(_) => "radix_leaf",
            Self::Branch(_) => "radix_branch",
        }
    }

    fn encode(&self, h: &mut Sha256) {
        match self {
            Self::Leaf(values) => {
                h.update(b"radix64/leaf\0");
                values.encode(h);
            }
            Self::Branch(children) => {
                h.update(b"radix64/branch\0");
                children.encode(h);
            }
        }
    }

    // Vec's Content implementation only encodes. Values can own links too.
    fn walk<W: Visitor>(&mut self, visitor: &mut W) -> Result<(), W::Error> {
        match self {
            Self::Leaf(values) => values.iter_mut().try_for_each(|v| v.walk(visitor)),
            Self::Branch(children) => children.iter_mut().try_for_each(|b| b.walk(visitor)),
        }
    }

    fn share(&self, cache: &mut BlockCache) {
        match self {
            Self::Leaf(values) => values.iter().for_each(|v| v.share(cache)),
            Self::Branch(children) => children.iter().for_each(|b| b.share(cache)),
        }
    }
}

fn root_shift(len: u64) -> u32 {
    len.saturating_sub(1).max(1).ilog2() / BITS * BITS
}

fn digit(id: u32, shift: u32) -> usize {
    (u64::from(id) >> shift) as usize & (WIDTH - 1)
}

fn corrupt() -> KernelError {
    KernelError::new(ErrorCode::StorageCorrupt, "invalid radix path")
}

impl<T: Content> Radix<T> {
    pub(super) fn get(&self, id: u32, loader: &mut impl Loader) -> Result<Option<T>, KernelError> {
        if u64::from(id) >= self.len {
            return Ok(None);
        }
        let mut shift = root_shift(self.len);
        let mut page = loader.load(&self.root)?;
        loop {
            let index = digit(id, shift);
            match &*page {
                Page::Leaf(values) if shift == 0 && values.len() <= WIDTH => {
                    return values.get(index).cloned().map(Some).ok_or_else(corrupt);
                }
                Page::Branch(children) if shift > 0 && children.len() <= WIDTH => {
                    page = loader.load(children.get(index).ok_or_else(corrupt)?)?;
                    shift -= BITS;
                }
                _ => return Err(corrupt()),
            }
        }
    }

    /// Writers operate on fully resident trees. Only an append may grow the
    /// right spine, and a new level reuses the entire old root as child zero.
    pub(super) fn push(&mut self, value: T) -> Result<u32, KernelError> {
        let id = u32::try_from(self.len).map_err(|_| {
            KernelError::new(ErrorCode::BudgetExceeded, "radix slot space exhausted")
        })?;
        let shift = root_shift(self.len + 1);
        if shift > root_shift(self.len) {
            if self.root.body.is_none() {
                return Err(corrupt());
            }
            self.root = Block::new(Page::Branch(vec![self.root.clone()]));
        }
        let leaf = self.leaf_mut(id, shift, true)?;
        if leaf.len() != digit(id, 0) {
            return Err(corrupt());
        }
        leaf.push(value);
        self.len += 1;
        Ok(id)
    }

    pub(super) fn set(&mut self, id: u32, value: T) -> Result<(), KernelError> {
        if u64::from(id) >= self.len {
            return Err(KernelError::new(ErrorCode::NotFound, "unknown radix slot"));
        }
        let leaf = self.leaf_mut(id, root_shift(self.len), false)?;
        *leaf.get_mut(digit(id, 0)).ok_or_else(corrupt)? = value;
        Ok(())
    }

    fn leaf_mut(
        &mut self,
        id: u32,
        mut shift: u32,
        append: bool,
    ) -> Result<&mut Vec<T>, KernelError> {
        let mut block = &mut self.root;
        loop {
            if block.body.is_none() {
                return Err(corrupt());
            }
            match block.edit() {
                Page::Leaf(values) if shift == 0 && values.len() <= WIDTH => return Ok(values),
                Page::Branch(children) if shift > 0 && children.len() <= WIDTH => {
                    let index = digit(id, shift);
                    shift -= BITS;
                    if append && index == children.len() {
                        children.push(Block::new(if shift == 0 {
                            Page::Leaf(Vec::new())
                        } else {
                            Page::Branch(Vec::new())
                        }));
                    }
                    block = children.get_mut(index).ok_or_else(corrupt)?;
                }
                _ => return Err(corrupt()),
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::blocks::Resident;
    use std::sync::Arc;

    #[test]
    fn dense_growth_preserves_slots_across_both_promotions() {
        let mut slots = Radix::default();
        for id in 0..4100u32 {
            assert_eq!(slots.get(id, &mut Resident).unwrap(), None);
            assert_eq!(slots.push(id + 10).unwrap(), id);
        }
        for id in 0..4100 {
            assert_eq!(slots.get(id, &mut Resident).unwrap(), Some(id + 10));
        }
        assert!(slots.set(4100, 1).is_err());
        assert_eq!(slots.push(1).unwrap(), 4100);
    }

    #[test]
    fn editing_detaches_one_path_and_restoring_reproduces_the_hash() {
        let mut slots = Radix::default();
        for id in 0..=4096u32 {
            slots.push(id).unwrap();
        }
        let mut cache = BlockCache::default();
        slots.seal(&mut cache);
        let old = slots.clone();
        slots.set(4095, 99).unwrap();
        let (Page::Branch(a), Page::Branch(b)) = (&*old.root, &*slots.root) else {
            panic!("expected two branches");
        };
        assert!(!std::ptr::eq(&*a[0], &*b[0]));
        assert!(std::ptr::eq(&*a[1], &*b[1]));
        slots.seal(&mut cache);
        assert_ne!(slots.digest(), old.digest());
        assert_eq!(old.get(4095, &mut Resident).unwrap(), Some(4095));
        assert_eq!(slots.get(4095, &mut Resident).unwrap(), Some(99));
        slots.set(4095, 4095).unwrap();
        slots.seal(&mut cache);
        assert_eq!(slots.digest(), old.digest());
    }

    // Round-trip every fetched body to leave all of its children unresolved.
    fn round_trip<T: Content>(body: &T) -> T {
        rmp_serde::from_slice(&rmp_serde::to_vec(body).unwrap()).unwrap()
    }

    #[derive(Default)]
    struct Cold {
        blocks: BlockCache,
        reads: Vec<&'static str>,
    }

    impl Loader for Cold {
        fn load<T: Content>(&mut self, block: &Block<T>) -> Result<Arc<T>, KernelError> {
            assert!(block.body.is_none());
            let saved = self.blocks.get::<T>(block.hash()).ok_or_else(corrupt)?;
            let body = round_trip(saved.as_ref());
            assert_eq!(body.digest(), block.hash());
            self.reads.push(body.metric_class());
            Ok(Arc::new(body))
        }
    }

    #[test]
    fn cold_read_follows_one_path_and_preserves_nested_links() {
        let mut slots = Radix::default();
        for id in 0..=4096u32 {
            slots.push(Block::new(id)).unwrap();
        }
        slots.seal(&mut BlockCache::default());
        let mut loader = Cold::default();
        slots.share(&mut loader.blocks);
        let mut cold = round_trip(&slots);
        assert!(cold.get(4097, &mut loader).unwrap().is_none());
        assert!(loader.reads.is_empty());
        let value = cold.get(4096, &mut loader).unwrap().unwrap();
        assert_eq!(loader.reads, ["radix_branch", "radix_branch", "radix_leaf"]);
        assert_eq!(*loader.load(&value).unwrap(), 4096);
        assert!(cold.set(0, Block::new(0)).is_err());
        assert!(cold.push(Block::new(0)).is_err());
    }
}
