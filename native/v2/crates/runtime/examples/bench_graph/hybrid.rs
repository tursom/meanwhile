//! Interleaved single-edge commits followed by reads of the same final head.
use super::*;
use std::collections::{BTreeMap, BTreeSet};
use std::sync::Arc;

const SOURCES: u32 = 32;
const UPDATES: u32 = 32;
const POINTS: usize = 64;
const POINT_SEED: u64 = 0x7a61_2026;

fn updated(i: u32) -> Edge {
    let mut e = edge(0, 0, 1, LINK);
    let Some(Value::Map(fields)) = e.components.get_mut(&LINK) else {
        unreachable!()
    };
    fields.insert("limit".into(), Value::Int((2 + i).into()));
    e
}

// A round is injective at BOTH endpoints, so neither direction exceeds degree + rounds.
fn additions(c: &Config, rounds: u32) -> Vec<Edge> {
    let n = u64::from(c.nodes);
    (0..rounds * SOURCES)
        .map(|i| {
            let src = u64::from(i % SOURCES) * n / u64::from(SOURCES);
            let dst = (src + n / 2 + 1 + u64::from(i / SOURCES)) % n;
            edge(
                n * u64::from(c.degree) + u64::from(i),
                src as u32,
                dst as u32,
                LINK,
            )
        })
        .collect()
}

fn check(snap: &dyn Snapshot, e: &Edge, present: bool) -> Result<()> {
    let scope = scope();
    assert_eq!(
        snap.read_edge_arc(&scope, &e.id)?.as_deref(),
        present.then_some(e)
    );
    for (dir, at, peer) in [
        (Direction::Outgoing, &e.src, &e.dst),
        (Direction::Incoming, &e.dst, &e.src),
    ] {
        let (rows, more) = snap.scan_adj(&scope, at, dir, None, 0)?;
        assert!(!more);
        let mut found = rows.iter().filter(|a| a.edge_id == e.id);
        assert_eq!(
            found.next().map(|a| (&a.peer, a.generation)),
            present.then_some((peer, e.generation))
        );
        assert!(found.next().is_none());
    }
    Ok(())
}

fn write_batch(
    db: &mut Db,
    label: &str,
    edges: &[Edge],
    replace: bool,
    rows: &mut Vec<String>,
) -> Result<()> {
    if edges.is_empty() {
        return Ok(());
    }
    let pinned = db.snapshot()?;
    let mut series = Series::default();
    let mut logical = None;
    let original = updated(0);
    for (i, e) in edges.iter().enumerate() {
        let bytes = patch_bytes(&PatchOp::PutEdge {
            scope: scope(),
            edge: e.clone(),
        })?;
        assert_eq!(*logical.get_or_insert(bytes), bytes);
        let old = db.snapshot()?;
        let rev = old.revision();
        db.write(e.clone(), rev, replace, &mut series)?;
        let head = db.snapshot()?;
        assert_eq!(head.revision().0, rev.0 + 1);
        assert_eq!(old.revision(), rev);
        let previous = if !replace {
            e
        } else if i == 0 {
            &original
        } else {
            &edges[i - 1]
        };
        check(&*old, previous, replace)?;
        check(&*head, e, true)?;
    }
    let head = db.snapshot()?;
    if replace {
        check(&*pinned, &original, true)?;
        check(&*head, edges.last().unwrap(), true)?;
    } else {
        for e in edges {
            check(&*pinned, e, false)?;
            check(&*head, e, true)?;
        }
    }
    let op = if replace {
        "replace_edge"
    } else {
        "append_edge"
    };
    let rounds = edges.len();
    let logical = logical.unwrap();
    let amplification =
        series.samples.written.iter().sum::<u64>() as f64 / (rounds * logical) as f64;
    rows.push(format!(r#"{{{label},"case":"write","op":"{op}","rounds":{rounds},"patch_bytes":{logical},"write_amplification":{amplification},{}}}"#,series.json()));
    Ok(())
}

// Select distinct original IDs, reproducible even when append_rounds changes.
fn point_ids(count: u64) -> Vec<EdgeId> {
    let mut x = POINT_SEED;
    let mut seen = BTreeSet::new();
    let mut ids = Vec::with_capacity(POINTS);
    while ids.len() < POINTS {
        x ^= x << 13;
        x ^= x >> 7;
        x ^= x << 17;
        let i = x % count;
        if seen.insert(i) {
            ids.push(EdgeId(format!("e{i:020}")));
        }
    }
    ids
}

enum Work<'a> {
    Compute(Box<Query<'a>>),
    Points(Vec<EdgeId>),
}
#[derive(Debug, PartialEq)]
enum Answer {
    Compute(ComputeResult),
    Points(Vec<Arc<Edge>>),
}
impl Work<'_> {
    fn execute(&self, db: &Db) -> Result<Answer> {
        // Never carry adjacency-derived ID hints across executions or into the point batch.
        let snap = db.snapshot()?;
        match self {
            Self::Compute(q) => Ok(Answer::Compute(q.execute_snapshot(snap)?)),
            Self::Points(ids) => {
                let scope = scope();
                let mut values = Vec::with_capacity(ids.len());
                for id in ids {
                    values.push(
                        snap.read_edge_arc(&scope, id)?
                            .ok_or("missing point edge")?,
                    );
                }
                Ok(Answer::Points(values))
            }
        }
    }
}

fn resident(
    c: &Config,
    db: &Db,
    work: &Work<'_>,
    label: &str,
    rows: &mut Vec<String>,
) -> Result<(String, Answer)> {
    let expected = work.execute(db)?;
    let (hits, digest) = match &expected {
        Answer::Compute(r) => {
            if !r.complete
                || r.truncated_by.is_some()
                || !r.pending_overlay_refs.is_empty()
                || r.items.len() < 2
            {
                return Err(format!(
                    "invalid traversal {label}: {:?}, {} hits",
                    r.truncated_by,
                    r.items.len()
                )
                .into());
            }
            (r.items.len(), Sha256::digest(format!("{r:?}")))
        }
        Answer::Points(edges) => {
            let Work::Points(ids) = work else {
                unreachable!()
            };
            assert!(edges.iter().map(|e| &e.id).eq(ids));
            (edges.len(), Sha256::digest(format!("{edges:?}")))
        }
    };
    for _ in 1..c.warmup {
        assert_eq!(work.execute(db)?, expected);
    }
    let mut series = Series::default();
    for _ in 0..c.samples {
        assert_eq!(series.measure(|| work.execute(db))?, expected);
    }
    assert!(series.samples.blocks.iter().all(|&n| n == 0));
    let query = format!(
        r#"{label},"hits":{hits},"result_sha256":"{}""#,
        hex::encode(digest)
    );
    rows.push(format!(
        r#"{{{query},"case":"resident",{}}}"#,
        series.json()
    ));
    Ok((query, expected))
}

pub(crate) fn run(c: &Config, backend: &str, layout: &str, rows: &mut Vec<String>) -> Result<()> {
    let kind = match layout {
        "base" => Layout::Base,
        "radix" => Layout::Radix,
        "scatter" => Layout::Scatter,
        "hybrid" => Layout::Hybrid,
        "hybrid-ordered" => Layout::HybridOrdered,
        "flat-scatter" => Layout::FlatScatter,
        _ => return Err(format!("invalid hybrid layout {layout}").into()),
    };
    let rounds = c.append_rounds.unwrap_or(4);
    let edges = u64::from(c.nodes) * u64::from(c.degree);
    if c.nodes < SOURCES
        || edges < POINTS as u64
        || c.degree > 64
        || rounds > 64 - c.degree
        || edges + u64::from(rounds * SOURCES) > u64::from(u32::MAX)
    {
        return Err("hybrid requires >=32 nodes, >=64 original edges, <=u32::MAX final edges and degree + append-rounds <=64".into());
    }
    let dir = tempfile::tempdir()?;
    let uri = format!("{backend}:{}", dir.path().join("db").display());
    let packs = packs();
    let registry = OperatorRegistry::with_builtins();
    let label = format!(
        r#""scenario":"hybrid","backend":"{backend}","layout":"{layout}","append_rounds":{rounds}"#
    );
    let mut init = Series::default();
    let mut db = build(c, backend, &uri, &packs, kind, &mut init)?;
    let added = additions(c, rounds);
    write_batch(&mut db, &label, &added, false, rows)?;
    write_batch(
        &mut db,
        &label,
        &(1..=UPDATES).map(updated).collect::<Vec<_>>(),
        true,
        rows,
    )?;
    let revision = db.snapshot()?.revision();
    let mut paired = Vec::new();
    for (dir, direction) in [
        (Direction::Outgoing, "outgoing"),
        (Direction::Incoming, "incoming"),
    ] {
        let mut reference = None;
        for (op, filtered) in [("bfs", false), ("bfs", true), ("shortest_path", true)] {
            let work = Work::Compute(Box::new(Query {
                packs: &packs,
                registry: &registry,
                token: token(filtered),
                spec: directed_spec(op, HOPS, filtered, None, dir),
            }));
            let name = format!(
                r#"{label},"op":"{op}","direction":"{direction}","hops":{HOPS},"guard":{filtered},"allowed_tags":{filtered}"#
            );
            let (query, expected) = resident(c, &db, &work, &name, rows)?;
            // Unit costs and passing filters imply the same distances, even with wraparound.
            let Answer::Compute(r) = &expected else {
                unreachable!()
            };
            let distances: BTreeMap<_, _> = r
                .items
                .iter()
                .map(|h| (h.entity.clone(), h.depth))
                .collect();
            assert_eq!(distances.len(), r.items.len());
            assert_eq!(
                reference.get_or_insert_with(|| distances.clone()),
                &distances
            );
            paired.push((work, query, expected));
        }
    }
    let work = Work::Points(point_ids(edges));
    let name = format!(
        r#"{label},"op":"read_edge","direction":"none","hops":0,"guard":false,"allowed_tags":false,"point_seed":{POINT_SEED}"#
    );
    let (query, expected) = resident(c, &db, &work, &name, rows)?;
    paired.push((work, query, expected));
    drop(db);
    let mut disk = 0;
    let mut cache = 0;
    if backend != "memory" {
        disk = scale::disk_bytes(dir.path())?;
        cache = c.cache_generation.map_or(2048, |n| n.get());
        for (work, query, expected) in paired {
            let mut cold = Series::default();
            let mut warm = Series::default();
            for _ in 0..c.samples {
                let start = Instant::now();
                let reopened = reopen(c, backend, &uri, &packs, kind)?;
                cold.samples.reopen.push(start.elapsed().as_nanos() as u64);
                let first = cold.measure(|| work.execute(&reopened))?;
                let second = warm.measure(|| work.execute(&reopened))?;
                assert_eq!(first, expected);
                assert_eq!(second, expected);
                let snap = reopened.snapshot()?;
                assert_eq!(snap.revision(), revision);
                check(&*snap, &updated(UPDATES), true)?;
                for e in &added {
                    check(&*snap, e, true)?;
                }
            }
            for (case, series) in [("cold", cold), ("warm", warm)] {
                rows.push(format!(r#"{{{query},"case":"{case}",{}}}"#, series.json()));
            }
        }
    }
    let final_edges = edges + added.len() as u64;
    rows.push(format!(r#"{{{label},"case":"populate","edges":{edges},"final_edges":{final_edges},"disk_bytes":{disk},"cache_generation":{cache},{}}}"#,init.json()));
    Ok(())
}
