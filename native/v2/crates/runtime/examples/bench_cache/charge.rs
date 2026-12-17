//! Linux calibration in a fresh process per block shape. These are estimates
//! for this fixture, not a generic size calculator for arbitrary blueprints.
use super::*;
use std::{collections::BTreeMap, hint::black_box, sync::Arc};

fn dirty() -> Result<usize> {
    let rollup = fs::read_to_string("/proc/self/smaps_rollup")?;
    Ok(rollup
        .lines()
        .find_map(|s| {
            s.strip_prefix("Private_Dirty:")?
                .split_whitespace()
                .next()?
                .parse::<usize>()
                .ok()
        })
        .ok_or("missing Private_Dirty")?
        * 1024)
}

fn measure<T>(build: impl Fn() -> T, guess: usize) -> Result<usize> {
    let copies = (8 * 1024 * 1024 / guess).max(64);
    let mut data = Vec::with_capacity(copies);
    let before = dirty()?;
    for _ in 0..copies {
        data.push(Arc::new(build()));
    }
    let delta = dirty()?.checked_sub(before).ok_or("invalid measurement")?;
    black_box(&data);
    // The temporary Vec of references isn't part of the cached payload.
    Ok((delta / copies).saturating_sub(size_of::<Arc<T>>()).max(1))
}

fn map<K: Ord, V>(n: usize, f: impl Fn(usize) -> (K, V)) -> BTreeMap<K, V> {
    let mut m = BTreeMap::new();
    for i in 0..n {
        let (k, v) = f(i);
        m.insert(k, v);
    }
    m
}

// Block<T> contains an optional SHA-256 and an optional Arc. Only the address
// is present after decoding. Keep the fixture's fixed-width strings and nested
// maps; they account for most of the retained bytes in entity leaves.
fn link() -> (Option<Hash32>, Option<Arc<u64>>) {
    (Some(Hash32([0; 32])), None)
}
fn node_id(i: usize) -> NodeId {
    NodeId(format!("n{i:010}").into_boxed_str().into())
}
fn edge_id(i: usize) -> EdgeId {
    EdgeId(format!("e{i:020}").into_boxed_str().into())
}

pub(super) fn charge(class: &str, n: usize) -> Result<usize> {
    if n > 64 {
        return Err("invalid fixture shape".into());
    }
    match class {
        "scope" => measure(
            || {
                (
                    std::array::from_fn::<_, 4, _>(|_| map(64, |i| (i as u8, link()))),
                    [0u64; 14],
                )
            },
            24_000,
        ),
        "node_branch" | "edge_branch" | "adj_branch" => {
            measure(|| (map(n, |i| (i as u8, link())), n), 100 * n.max(1))
        }
        "adj_leaf" => measure(
            || (map(n, |i| (node_id(i), link())), 0usize),
            130 * n.max(1),
        ),
        "node_leaf" => measure(
            || {
                (
                    map(n, |i| {
                        let node = Node {
                            id: node_id(i),
                            generation: Generation(1),
                            components: [(
                                CompTypeId(0),
                                Value::Map([("tag".into(), Value::Str("ok".into()))].into()),
                            )]
                            .into(),
                        };
                        (node_id(i), Arc::new(node))
                    }),
                    0usize,
                )
            },
            2500 * n.max(1),
        ),
        "edge_leaf" => measure(
            || {
                (
                    map(n, |i| {
                        let mut e = edge(i as u64, 0, 1, LINK);
                        e.id = edge_id(i);
                        e.src = node_id(0);
                        e.dst = node_id(1);
                        (edge_id(i), Arc::new(e))
                    }),
                    0usize,
                )
            },
            2700 * n.max(1),
        ),
        "node_adj" => measure(|| (link(), map(1, |_| (LINK, link()))), 700),
        "directory" => measure(
            || (map(1, |_| (edge_id(0), (1u8, link()))), [0usize; 3]),
            1000,
        ),
        "adj_page" => measure(
            || {
                (0..n)
                    .map(|i| meanwhile_store::AdjEntry {
                        edge_id: edge_id(i),
                        peer: node_id(i),
                        generation: Generation(1),
                        comp_bitset: Default::default(),
                    })
                    .collect::<Vec<_>>()
            },
            640,
        ),
        _ => Err(format!("unmodelled block {class}").into()),
    }
}
