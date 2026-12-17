use super::{
    policy::{Live, Policy},
    *,
};
use std::{collections::HashMap, sync::Barrier, thread, time::Instant};

fn query(
    db: &PersistentBackend,
    p: &CompiledPackSet,
    wide: bool,
    root: u32,
) -> Result<ComputeResult> {
    let snapshot = db.open_snapshot("main", None)?;
    let token = token(true);
    let working = Default::default();
    let view = runtime::view::view(&*snapshot, p, &token, &working, &[])?;
    let spec = if wide {
        spec("shortest_path", 4, true, None)
    } else {
        spec("bfs", 3, true, None)
    };
    let result = OperatorRegistry::with_builtins().execute(
        &spec,
        &[(seed(root), None)],
        &view,
        p,
        &mut ReadTracker::default(),
        &mut BudgetMeter::new(Default::default()),
    )?;
    assert!(result.complete && result.items.len() > 1);
    Ok(result)
}

fn measured(
    db: &PersistentBackend,
    p: &CompiledPackSet,
    wide: bool,
    root: u32,
    expected: &ComputeResult,
) -> String {
    let before = graph_metrics();
    let start = Instant::now();
    let result = query(db, p, wide, root).unwrap();
    let elapsed = start.elapsed().as_nanos();
    let after = graph_metrics();
    assert_eq!(&result, expected);
    format!("{elapsed},{},{}", after.0 - before.0, after.1 - before.1)
}

/// Exercise the shipped implementation without a trace, experimental policy
/// or calibration table. Reopen the same synthetic database for each budget.
pub(super) fn production(uri: &str) -> Result<()> {
    let p = &packs();
    let mut expected = None;
    println!("policy,round,elapsed_ns,reads,encoded_bytes,budget,charged,entries,hits,evictions,bypasses");
    for policy in ["dual4096", "default", "lru256"] {
        let db = match policy {
            "dual4096" => {
                let mut db = PersistentBackend::open(uri, p, vec![])?;
                db.benchmark_read_cache(2048.try_into()?)?;
                db
            }
            "default" => PersistentBackend::open(uri, p, vec![])?,
            _ => PersistentBackend::open_with_read_cache(uri, p, vec![], 256 << 20)?,
        };
        for i in 0..6 {
            let start = Instant::now();
            let before = graph_metrics();
            let result = query(&db, p, true, 0)?;
            let elapsed = start.elapsed().as_nanos();
            let after = graph_metrics();
            if let Some(reference) = &expected {
                assert_eq!(&result, reference);
            } else {
                expected = Some(result);
            }
            let reads = after.0 - before.0;
            let bytes = after.1 - before.1;
            if policy == "dual4096" {
                println!("{policy},{i},{elapsed},{reads},{bytes},,,,,,");
            } else {
                let s = db.read_cache_stats()?;
                assert!(s.estimated_bytes <= s.budget_bytes);
                println!(
                    "{policy},{i},{elapsed},{reads},{bytes},{},{},{},{},{},{}",
                    s.budget_bytes, s.estimated_bytes, s.entries, s.hits, s.evictions, s.bypasses
                );
            }
        }
    }
    Ok(())
}

pub(super) fn run(uri: &str, n: u32, weights: &Path) -> Result<()> {
    let p = &packs();
    let mut shapes = HashMap::new();
    for row in fs::read_to_string(weights)?.lines().skip(1) {
        let mut fields = row.split(',');
        let class = fields.next().ok_or("class")?.to_owned();
        let len = fields.next().ok_or("size")?.parse::<usize>()?;
        let payload = fields.next().ok_or("payload")?.parse::<usize>()?;
        shapes.entry(class).or_insert_with(|| vec![0; 65])[len] = payload;
    }
    let open = || PersistentBackend::open(uri, p, vec![]);
    let baseline = open()?;
    let a = 0;
    let b = n / 7 + 17;
    let large = query(&baseline, p, true, a)?;
    let hot = [
        query(&baseline, p, false, a)?,
        query(&baseline, p, false, b)?,
    ];
    let mut scans = vec![];
    for i in 1..=4 {
        let root = (i * 2654435761u64 % u64::from(n)) as u32;
        scans.push((root, query(&baseline, p, true, root)?));
    }
    drop(baseline);
    println!("policy,mib,case,round,thread,iteration,elapsed_ns,misses,bytes");
    for (pass, mib) in [64, 256].into_iter().enumerate() {
        let mut kinds = [Policy::Dual, Policy::Lru, Policy::Clock, Policy::Multi];
        if pass == 1 {
            kinds.reverse();
        }
        for kind in kinds {
            let init = || -> Result<PersistentBackend> {
                let mut db = open()?;
                db.benchmark_policy(Box::new(Live::new(kind, mib * 1024 * 1024, shapes.clone())))?;
                Ok(db)
            };
            let db = init()?;
            for i in 0..6 {
                let sample = measured(&db, p, true, a, &large);
                println!("{kind:?},{mib},path,0,0,{i},{sample}");
            }
            drop(db);
            let db = &init()?;
            for (id, &root) in [a, b].iter().enumerate() {
                assert_eq!(query(db, p, false, root)?, hot[id]);
            }
            for (round, (scan, expected)) in scans.iter().enumerate() {
                // One common handle and the unchanged store mutex. Start all
                // four participants together. No results are compared on time.
                let barrier = &Barrier::new(4);
                let hot = &hot;
                let results = thread::scope(|s| {
                    let handles: Vec<_> = (0..4)
                        .map(|worker| {
                            s.spawn(move || {
                                barrier.wait();
                                if worker == 0 {
                                    return vec![measured(db, p, true, *scan, expected)];
                                }
                                let j = usize::from(worker == 3);
                                (0..16)
                                    .map(|_| measured(db, p, false, [a, b][j], &hot[j]))
                                    .collect()
                            })
                        })
                        .collect();
                    handles
                        .into_iter()
                        .map(|h| h.join().unwrap())
                        .collect::<Vec<_>>()
                });
                for (worker, samples) in results.iter().enumerate() {
                    let case = if worker == 0 { "scan" } else { "interactive" };
                    for (i, sample) in samples.iter().enumerate() {
                        println!("{kind:?},{mib},{case},{round},{worker},{i},{sample}");
                    }
                }
            }
        }
    }
    Ok(())
}
