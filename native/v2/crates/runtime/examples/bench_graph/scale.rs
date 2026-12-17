//! One graph per scale/backend. Resident measurements precede every reopen.
use super::*;
use meanwhile_store::{
    graph_profile, patch_bytes, GraphProfile, ManageCommand, PatchOp, Receipt, ScopedChangeSet,
    Snapshot,
};
use std::{path::Path, sync::Barrier, thread};

#[derive(Default)]
pub(super) struct Series {
    pub(super) samples: Samples,
    totals: GraphProfile,
}
impl Series {
    pub(super) fn measure<T>(&mut self, f: impl FnOnce() -> Result<T>) -> Result<T> {
        let (value, p) = graph_profile(|| self.samples.measure(f));
        let value = value?;
        let t = &mut self.totals;
        t.key_sha_ns += p.key_sha_ns;
        t.cache_hits += p.cache_hits;
        t.evictions += p.evictions;
        t.transactions += p.transactions;
        for (key, b) in p.blocks {
            let total = t.blocks.entry(key).or_default();
            total.reads += b.reads;
            total.bytes += b.bytes;
            total.kv_ns += b.kv_ns;
            total.decode_ns += b.decode_ns;
            total.verify_ns += b.verify_ns;
            total.writes += b.writes;
            total.written += b.written;
        }
        Ok(value)
    }
    pub(super) fn json(&self) -> String {
        let t = &self.totals;
        assert_eq!(
            t.blocks.values().map(|b| b.reads).sum::<u64>(),
            self.samples.blocks.iter().sum::<u64>()
        );
        assert_eq!(
            t.blocks.values().map(|b| b.bytes).sum::<u64>(),
            self.samples.bytes.iter().sum::<u64>()
        );
        assert_eq!(
            t.blocks.values().map(|b| b.written).sum::<u64>(),
            self.samples.written.iter().sum::<u64>()
        );
        let blocks=t.blocks.iter().map(|(name,b)|format!(r#""{name}":{{"reads":{},"bytes":{},"kv_ns":{},"decode_ns":{},"verify_ns":{},"writes":{},"written":{}}}"#,b.reads,b.bytes,b.kv_ns,b.decode_ns,b.verify_ns,b.writes,b.written)).collect::<Vec<_>>().join(",");
        format!(
            r#"{},"key_sha_ns":{},"cache_hits":{},"evictions":{},"transactions":{},"blocks":{{{blocks}}}"#,
            self.samples.json(),
            t.key_sha_ns,
            t.cache_hits,
            t.evictions,
            t.transactions
        )
    }
}

pub(super) fn disk_bytes(path: &Path) -> std::io::Result<u64> {
    if path.is_file() {
        return Ok(path.metadata()?.len());
    }
    std::fs::read_dir(path)?.try_fold(0, |size, file| Ok(size + disk_bytes(&file?.path())?))
}

pub(super) struct Query<'a> {
    pub(super) packs: &'a CompiledPackSet,
    pub(super) registry: &'a OperatorRegistry,
    pub(super) token: AuthorityToken,
    pub(super) spec: GraphOpSpec,
}
impl Query<'_> {
    fn execute(&self, db: &dyn WorldStore) -> Result<ComputeResult> {
        self.execute_snapshot(db.open_snapshot("main", None)?)
    }
    pub(super) fn execute_snapshot(&self, snapshot: Box<dyn Snapshot>) -> Result<ComputeResult> {
        let working = Default::default();
        let view = runtime::view::view(&*snapshot, self.packs, &self.token, &working, &[])?;
        Ok(self.registry.execute(
            &self.spec,
            &[(seed(0), None)],
            &view,
            self.packs,
            &mut ReadTracker::default(),
            &mut BudgetMeter::new(Default::default()),
        )?)
    }
}

pub(super) fn resident(
    c: &Config,
    label: &str,
    execute: impl Fn() -> Result<ComputeResult>,
) -> Result<(ComputeResult, String)> {
    let expected = execute()?;
    if !expected.complete || expected.items.len() < 2 {
        return Err(format!("incomplete traversal {label}").into());
    }
    for _ in 1..c.warmup {
        assert_eq!(execute()?, expected);
    }
    // Keep the original HAMT timer for the gate. Time the key digest
    // separately on a second pass to avoid counting its probes there.
    let mut hot = Samples::default();
    let mut sha = Series::default();
    for _ in 0..c.samples {
        assert_eq!(hot.measure(&execute)?, expected);
    }
    for _ in 0..c.samples {
        assert_eq!(sha.measure(&execute)?, expected);
    }
    assert!(hot.blocks.iter().all(|&n| n == 0));
    let stats = format!(
        r#""separate_key_sha_ns":{},{}"#,
        sha.totals.key_sha_ns,
        hot.json()
    );
    Ok((expected, stats))
}

pub(super) fn open_native(
    c: &Config,
    backend: &str,
    uri: &str,
    packs: &CompiledPackSet,
) -> Result<Box<dyn WorldStore>> {
    if backend == "memory" {
        Ok(Box::new(MemoryBackend::new(packs, vec![])))
    } else {
        let mut store = PersistentBackend::open(uri, packs, vec![])?;
        // Keep scale/layout comparisons on their original block-count baseline.
        store.benchmark_read_cache(c.cache_generation.unwrap_or(2048.try_into()?))?;
        Ok(Box::new(store))
    }
}

pub(super) fn run(c: &Config, backend: &str, rows: &mut Vec<String>) -> Result<()> {
    let dir = tempfile::tempdir()?;
    let uri = format!("{backend}:{}", dir.path().join("db").display());
    let packs = packs();
    let registry = OperatorRegistry::with_builtins();
    let open = || open_native(c, backend, &uri, &packs);
    let mut db = open()?;
    let mut init = Series::default();
    init.measure(|| populate(&*db, c, "regular"))?;
    let edges = c.nodes as u64 * c.degree as u64;
    eprintln!(
        "{backend} populated {} nodes, {edges} edges in {} ms",
        c.nodes,
        init.samples.latency[0] / 1_000_000
    );
    let mut paired = vec![];
    for hops in 2..=c.hops.max(2) {
        for op in ["bfs", "shortest_path", "propagate"] {
            for (guard, tags) in [(false, false), (false, true), (true, false), (true, true)] {
                let point = op == "bfs" && !guard && !tags;
                if hops < 3 && !point {
                    continue;
                }
                let q = Query {
                    packs: &packs,
                    registry: &registry,
                    token: token(tags),
                    spec: spec(op, hops, guard, None),
                };
                let label = format!(
                    r#""backend":"{backend}","op":"{op}","hops":{hops},"guard":{guard},"allowed_tags":{tags}"#
                );
                let (expected, stats) = resident(c, &label, || q.execute(&*db))?;
                rows.push(format!(
                    r#"{{{label},"case":"resident","hits":{},{stats}}}"#,
                    expected.items.len(),
                ));
                if point || (hops == c.hops && guard && tags) {
                    paired.push((q, label, expected));
                }
            }
        }
    }
    let mut disk = 0;
    if backend != "memory" {
        for (q, label, expected) in paired {
            let mut cold = Series::default();
            let mut warm = Series::default();
            for _ in 0..c.samples {
                drop(db);
                if disk == 0 {
                    disk = disk_bytes(dir.path())?;
                }
                let start = Instant::now();
                db = open()?;
                cold.samples.reopen.push(start.elapsed().as_nanos() as u64);
                assert_eq!(cold.measure(|| q.execute(&*db))?, expected);
                assert_eq!(warm.measure(|| q.execute(&*db))?, expected);
            }
            for (case, series) in [("cold", cold), ("warm", warm)] {
                rows.push(format!(
                    r#"{{{label},"case":"{case}","hits":{},{}}}"#,
                    expected.items.len(),
                    series.json()
                ));
            }
        }
    }
    rows.push(format!(
        r#"{{"backend":"{backend}","case":"populate","edges":{edges},"disk_bytes":{disk},"cache_generation":{},{}}}"#,
        if backend=="memory" {0} else {c.cache_generation.map_or(2048,|n|n.get())},init.json()
    ));
    branch_load(c, &*db, backend, rows)?;
    Ok(())
}

// Use two independent branch heads on one handle. Each reader checks a moving
// head and a pinned parent. The other branch's new edges must stay invisible.
fn branch_load(
    c: &Config,
    db: &dyn WorldStore,
    backend: &str,
    rows: &mut Vec<String>,
) -> Result<()> {
    let branches = ["left", "right"];
    for branch in branches {
        db.manage(ManageCommand::CreateBranch {
            name: branch.into(),
            from_branch: "main".into(),
            at: None,
        })?;
    }
    let barrier = Barrier::new(4);
    let base = c.nodes as u64 * c.degree as u64;
    let rounds = c.samples.max(10);
    let make = |side: u64, i: u32| {
        edge(
            base + 2 * u64::from(i) + side,
            c.nodes - 1,
            side as u32,
            LINK,
        )
    };
    let scope = scope();
    let patch = |side, i| PatchOp::PutEdge {
        scope: scope.clone(),
        edge: make(side, i),
    };
    let logical = patch_bytes(&patch(0, 0))?;
    // Resolve the fallible setup before any participant waits at the barrier.
    let snapshots = branches
        .iter()
        .map(|branch| -> Result<_> {
            Ok((
                db.open_snapshot(branch, None)?.revision(),
                db.open_snapshot("main", None)?,
            ))
        })
        .collect::<Result<Vec<_>>>()?;
    let start = Instant::now();
    thread::scope(|threads| -> Result<()> {
        let mut workers = vec![];
        let barrier = &barrier;
        let scope = &scope;
        for (i, (branch, (mut rev, pinned))) in branches.into_iter().zip(snapshots).enumerate() {
            let side = i as u64;
            workers.push(threads.spawn(move || -> std::result::Result<_, String> {
                let mut commits = Series::default();
                barrier.wait();
                for i in 0..rounds {
                    let changes = ScopedChangeSet {
                        patches: vec![patch(side, i)],
                        outbox: vec![],
                    };
                    let receipt = Receipt {
                        request_id: format!("{branch}-{i}"),
                        request_digest: Hash32([side as u8; 32]),
                        revision: rev,
                        payload: Value::Null,
                    };
                    rev = commits
                        .measure(|| Ok(db.commit(branch, rev, changes, receipt)?))
                        .map_err(|e| e.to_string())?;
                }
                Ok((branch, "write", commits))
            }));
            workers.push(threads.spawn(move || -> std::result::Result<_, String> {
                let mut reads = Series::default();
                barrier.wait();
                for i in 0..rounds {
                    reads
                        .measure(|| {
                            let snap = db.open_snapshot(branch, None)?;
                            let id = make(side, i).id;
                            assert!(pinned.read_edge_arc(scope, &id)?.is_none());
                            assert!(snap.read_edge_arc(scope, &make(1 - side, i).id)?.is_none());
                            let (adj, _) = snap.scan_adj(
                                scope,
                                &make(side, i).src,
                                Direction::Outgoing,
                                None,
                                0,
                            )?;
                            assert!(!adj.is_empty());
                            Ok(())
                        })
                        .map_err(|e| e.to_string())?;
                }
                Ok((branch, "read", reads))
            }));
        }
        let results = workers
            .into_iter()
            .map(|w| w.join().expect("branch worker"))
            .collect::<std::result::Result<Vec<_>, _>>()?;
        let wall = start.elapsed().as_nanos();
        for (branch, op, series) in results {
            rows.push(format!(r#"{{"backend":"{backend}","case":"branches","branch":"{branch}","op":"{op}","rounds":{rounds},"wall_ns":{wall},"patch_bytes":{logical},{}}}"#,series.json()));
        }
        Ok(())
    })?;
    for (i, branch) in branches.into_iter().enumerate() {
        let snap = db.open_snapshot(branch, None)?;
        for j in 0..rounds {
            for side in [0, 1] {
                let id = make(side, j).id;
                assert_eq!(snap.read_edge_arc(&scope, &id)?.is_some(), side == i as u64);
            }
        }
    }
    Ok(())
}
