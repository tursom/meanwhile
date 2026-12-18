//! Sorted leaf pages addressed by their smallest key. Splitting a full page
//! does not move the contents of any subsequent page.
use crate::blocks::{links, Block, Content, Loader};
use crate::KernelError;
use serde::{Deserialize, Serialize};
use sha2::Sha256;
use std::collections::BTreeMap;

pub(crate) const PAGE_SIZE: usize = 64;

#[derive(Clone, Serialize, Deserialize)]
#[serde(bound(deserialize = "K: Ord + Deserialize<'de>"))]
pub(crate) struct Pages<K, V>(BTreeMap<K, Block<BTreeMap<K, V>>>);

impl<K, V> Default for Pages<K, V> {
    fn default() -> Self {
        Self(BTreeMap::new())
    }
}

impl<K: Content + Ord, V: Content> Pages<K, V> {
    pub fn resolve_key<L: Loader>(&mut self, key: &K, loader: &mut L) -> Result<(), KernelError> {
        if !L::RESIDENT {
            let start = self
                .0
                .range(..=key)
                .next_back()
                .or_else(|| self.0.first_key_value())
                .map(|(k, _)| k.clone());
            if let Some(start) = start {
                self.0.get_mut(&start).unwrap().fetch(loader)?;
            }
        }
        Ok(())
    }
    pub fn is_empty(&self) -> bool {
        self.0.is_empty()
    }

    pub fn insert(&mut self, key: K, value: V) {
        let start = self
            .0
            .range(..=&key)
            .next_back()
            .or_else(|| self.0.first_key_value())
            .map(|(k, _)| k.clone());
        let mut page = start.and_then(|k| self.0.remove(&k)).unwrap_or_default();
        let entries = page.edit();
        entries.insert(key, value);
        if entries.len() > PAGE_SIZE {
            let split = entries.keys().nth(PAGE_SIZE / 2).unwrap().clone();
            let right = entries.split_off(&split);
            self.0.insert(split, Block::new(right));
        }
        self.0
            .insert(entries.first_key_value().unwrap().0.clone(), page);
    }

    pub fn remove(&mut self, key: &K) -> Option<V> {
        let (start, page) = self.0.range_mut(..=key).next_back()?;
        let old = page.edit().remove(key)?;
        if start == key {
            let page = self.0.remove(key).unwrap();
            if let Some((first, _)) = page.first_key_value() {
                self.0.insert(first.clone(), page);
            }
        }
        Some(old)
    }

    pub fn from(&self, key: &K) -> impl Iterator<Item = (&K, &V)> {
        let start = self.0.range(..=key).next_back().map_or(key, |(k, _)| k);
        let mut pages = self.0.range(start..);
        let first = pages
            .next()
            .map(|(_, p)| p.range(key..))
            .into_iter()
            .flatten();
        first.chain(pages.flat_map(|(_, p)| p.iter()))
    }

    #[cfg(test)]
    pub fn iter(&self) -> impl Iterator<Item = (&K, &V)> {
        self.0.values().flat_map(|page| page.iter())
    }

    /// Seek by page minimum and stop as soon as a prefix or limit ends.
    pub fn visit(
        &self,
        lower: Option<&K>,
        loader: &mut impl Loader,
        mut emit: impl FnMut(&K, &V) -> bool,
    ) -> Result<(), KernelError> {
        let Some(first) = self.0.first_key_value() else {
            return Ok(());
        };
        let start = lower
            .and_then(|k| self.0.range(..=k).next_back())
            .unwrap_or(first)
            .0;
        for (_, address) in self.0.range(start..) {
            let page = loader.load(address)?;
            let range = (
                lower.map_or(std::ops::Bound::Unbounded, std::ops::Bound::Included),
                std::ops::Bound::Unbounded,
            );
            for (key, value) in page.range(range) {
                if !emit(key, value) {
                    return Ok(());
                }
            }
        }
        Ok(())
    }
}

impl<K: Content + Ord, V: Content> Content for Pages<K, V> {
    fn encode(&self, h: &mut Sha256) {
        self.0.encode(h);
    }
    links!(0);
}

#[test]
fn split_rekey_delete_and_range_match_a_flat_map() {
    let mut pages = Pages::default();
    let mut flat = BTreeMap::new();
    let mut cache = crate::blocks::BlockCache::default();
    for n in 0..500u32 {
        let key = n * 137 % 503;
        pages.insert(key, n);
        flat.insert(key, n);
    }
    pages.seal(&mut cache);
    let pinned = pages.clone();
    for key in (0..503).step_by(2) {
        assert_eq!(pages.remove(&key), flat.remove(&key));
    }
    pages.seal(&mut cache);
    for start in 0..505 {
        assert!(pages.from(&start).eq(flat.range(start..)));
        let mut actual = vec![];
        pages
            .visit(Some(&start), &mut crate::blocks::Resident, |k, v| {
                actual.push((*k, *v));
                actual.len() < PAGE_SIZE
            })
            .unwrap();
        assert!(actual
            .iter()
            .copied()
            .eq(flat.range(start..).take(PAGE_SIZE).map(|(k, v)| (*k, *v))));
    }
    assert_eq!(pinned.iter().count(), 500);
    for key in flat.keys() {
        pages.remove(key);
    }
    assert!(pages.is_empty());
}
