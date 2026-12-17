//! ADJ-06. One backend and layout per process, including the native baseline.
use super::scale::{self, Query, Series};
use super::*;
use meanwhile_store::prototype::{Layout, Trial};
use meanwhile_store::{patch_bytes, PatchOp, Snapshot};
use sha2::{Digest, Sha256};

#[path = "hybrid.rs"]
pub(super) mod hybrid;

const HOPS: u32 = 4;
const WRITES: usize = 10;

enum Db {
    Base(Box<dyn WorldStore>),
    Prototype(Box<Trial>),
}

impl Db {
    fn snapshot(&self) -> Result<Box<dyn Snapshot>> {
        match self {
            Self::Base(db) => Ok(db.open_snapshot("main", None)?),
            Self::Prototype(trial) => Ok(trial.snapshot()),
        }
    }

    fn write(
        &mut self,
        edge: Edge,
        rev: Revision,
        replace: bool,
        writes: &mut Series,
    ) -> Result<()> {
        match self {
            Self::Base(db) => {
                let (changes, receipt) = put_edge(edge, rev.0);
                writes.measure(|| Ok(db.commit("main", rev, changes, receipt)?))?;
            }
            Self::Prototype(trial) if replace => writes.measure(|| Ok(trial.replace(edge)?))?,
            Self::Prototype(trial) => writes.measure(|| Ok(trial.append(edge)?))?,
        }
        Ok(())
    }
}

// Check both edge bodies and adjacency. The ten new IDs sort after all fixture IDs.
fn check_edges(snapshot: &dyn Snapshot, c: &Config, edges: &[Edge], visible: usize) -> Result<()> {
    let scope = scope();
    let mut adj = Vec::new();
    for page in 0.. {
        let (rows, more) =
            snapshot.scan_adj(&scope, &edges[0].src, Direction::Outgoing, None, page)?;
        adj.extend(rows);
        if !more {
            break;
        }
    }
    let offset = c.degree as usize;
    assert_eq!(adj.len(), offset + visible);
    for (i, edge) in edges.iter().enumerate() {
        let body = snapshot.read_edge_arc(&scope, &edge.id)?;
        assert_eq!(body.as_deref(), (i < visible).then_some(edge));
        if i < visible {
            assert_eq!(adj[offset + i].edge_id, edge.id);
            assert_eq!(adj[offset + i].peer, edge.dst);
        }
    }
    Ok(())
}

fn write_edges(db: &mut Db, c: &Config, edges: &[Edge]) -> Result<String> {
    let logical = patch_bytes(&PatchOp::PutEdge {
        scope: scope(),
        edge: edges[0].clone(),
    })?;
    let pinned = db.snapshot()?;
    check_edges(&*pinned, c, edges, 0)?;
    let mut writes = Series::default();
    let mut rev = pinned.revision();
    for (i, edge) in edges.iter().enumerate() {
        db.write(edge.clone(), rev, false, &mut writes)?;
        let head = db.snapshot()?;
        check_edges(&*pinned, c, edges, 0)?;
        check_edges(&*head, c, edges, i + 1)?;
        rev = head.revision();
    }
    Ok(format!(
        r#""case":"write","op":"put_edge","rounds":{WRITES},"patch_bytes":{logical},{}"#,
        writes.json()
    ))
}

pub(super) fn run(c: &Config, backend: &str, layout: &str, rows: &mut Vec<String>) -> Result<()> {
    let kind = match layout {
        "base" => Layout::Base,
        "slot" => Layout::Slot,
        "split" => Layout::Split,
        "radix" => Layout::Radix,
        "scatter" => Layout::Scatter,
        "scatter-nodes" => Layout::ScatterNodes,
        "scatter-edges" => Layout::ScatterEdges,
        _ => return Err(format!("invalid layout {layout}").into()),
    };
    // The regular fixture numbers the breadth-first tree consecutively from 0.
    let hits = (0..HOPS).fold(1u128, |n, _| 1 + n * u128::from(c.degree));
    if u128::from(c.nodes) < hits + 2 {
        return Err(format!("layouts needs at least {} nodes for degree {} to keep both write endpoints outside four hops", hits + 2, c.degree).into());
    }
    let dir = tempfile::tempdir()?;
    let uri = format!("{backend}:{}", dir.path().join("db").display());
    let packs = packs();
    let registry = OperatorRegistry::with_builtins();
    let label = format!(r#""backend":"{backend}","layout":"{layout}""#);
    let mut init = Series::default();
    let mut db = build(c, backend, &uri, &packs, kind, &mut init)?;
    let edges = u64::from(c.nodes) * u64::from(c.degree);
    eprintln!(
        "{backend}/{layout} populated {} nodes, {edges} edges in {} ms",
        c.nodes,
        init.samples.latency[0] / 1_000_000
    );

    let mut paired = Vec::new();
    for (op, filtered) in [
        ("bfs", false),
        ("bfs", true),
        ("shortest_path", true),
        ("propagate", true),
    ] {
        let q = Query {
            packs: &packs,
            registry: &registry,
            token: token(filtered),
            spec: spec(op, HOPS, filtered, None),
        };
        let query = format!(
            r#"{label},"op":"{op}","hops":{HOPS},"guard":{filtered},"allowed_tags":{filtered}"#
        );
        let (expected, stats) = scale::resident(c, &query, || q.execute_snapshot(db.snapshot()?))?;
        if expected.items.len() as u128 != hits
            || expected.truncated_by.is_some()
            || !expected.pending_overlay_refs.is_empty()
        {
            return Err(format!(
                "expected {hits} complete hits for {query}, got {}",
                expected.items.len()
            )
            .into());
        }
        let digest = hex::encode(Sha256::digest(format!("{expected:?}")));
        let query = format!(r#"{query},"hits":{hits},"result_sha256":"{digest}""#);
        rows.push(format!(r#"{{{query},"case":"resident",{stats}}}"#));
        paired.push((q, query, expected));
    }

    let added: Vec<_> = (0..WRITES)
        .map(|i| edge(edges + i as u64, c.nodes - 1, c.nodes - 2, LINK))
        .collect();
    let write = write_edges(&mut db, c, &added)?;
    rows.push(format!(r#"{{{label},{write}}}"#));
    drop(db);
    let mut disk = 0;
    let mut cache = 0;
    if backend != "memory" {
        disk = scale::disk_bytes(dir.path())?;
        cache = c.cache_generation.map_or(2048, |n| n.get());
        for (q, query, expected) in paired {
            let mut cold = Series::default();
            let mut warm = Series::default();
            for _ in 0..c.samples {
                let start = Instant::now();
                let reopened = reopen(c, backend, &uri, &packs, kind)?;
                cold.samples.reopen.push(start.elapsed().as_nanos() as u64);
                let execute = || q.execute_snapshot(reopened.snapshot()?);
                assert_eq!(cold.measure(execute)?, expected);
                assert_eq!(warm.measure(execute)?, expected);
                // Keep verification reads out of both the cold and warm working sets.
                check_edges(&*reopened.snapshot()?, c, &added, WRITES)?;
            }
            for (case, series) in [("cold", cold), ("warm", warm)] {
                rows.push(format!(r#"{{{query},"case":"{case}",{}}}"#, series.json()));
            }
        }
    }
    rows.push(format!(r#"{{{label},"case":"populate","edges":{edges},"disk_bytes":{disk},"cache_generation":{cache},{}}}"#,init.json()));
    Ok(())
}

fn build(
    c: &Config,
    backend: &str,
    uri: &str,
    packs: &CompiledPackSet,
    kind: Layout,
    init: &mut Series,
) -> Result<Db> {
    if kind == Layout::Base {
        let store = scale::open_native(c, backend, uri, packs)?;
        init.measure(|| populate(&*store, c, "regular"))?;
        Ok(Db::Base(store))
    } else {
        init.measure(|| {
            let (nodes, edges) = graph(c, "regular", |n| n, |e| e);
            let trial = Trial::build(kind, uri, packs, scope(), nodes, edges, LINK)?;
            Ok(Db::Prototype(Box::new(trial)))
        })
    }
}

fn reopen(
    c: &Config,
    backend: &str,
    uri: &str,
    packs: &CompiledPackSet,
    kind: Layout,
) -> Result<Db> {
    Ok(match kind {
        Layout::Base => Db::Base(scale::open_native(c, backend, uri, packs)?),
        _ => Db::Prototype(Box::new(Trial::reopen(uri, packs, c.cache_generation)?)),
    })
}
