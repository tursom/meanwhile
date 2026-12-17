//! Capture synthetic CAS access paths. Replay uses only anonymous integer IDs.
#![forbid(unsafe_code)]
use meanwhile_blueprint::{CompiledPackSet, GraphOpSpec};
use meanwhile_compute::{OperatorRegistry, ReadTracker};
use meanwhile_model::*;
#[cfg(test)]
use meanwhile_runtime::AnchorEdge;
use meanwhile_runtime::EphemeralBatch;
use meanwhile_store::{cache_trace, graph_metrics, graph_profile, PersistentBackend, WorldStore};
use std::{
    error::Error,
    fs,
    io::{BufWriter, Write},
    path::Path,
    process::Command,
};

#[allow(dead_code)]
#[path = "../src"]
mod runtime {
    pub(crate) mod view;
}
#[path = "bench_cache/charge.rs"]
mod charge;
#[allow(dead_code)]
#[path = "bench_graph/fixture.rs"]
mod fixture;
#[path = "bench_cache/live.rs"]
mod live;
#[path = "bench_cache/policy.rs"]
mod policy;
#[path = "bench_cache/replay.rs"]
mod replay;
use fixture::*;

type Result<T> = std::result::Result<T, Box<dyn Error>>;
struct Config {
    nodes: u32,
    degree: u32,
    hub_edges: u32,
}

fn rss_kib() -> u64 {
    fs::read_to_string("/proc/self/status")
        .unwrap_or_default()
        .lines()
        .find_map(|l| {
            l.strip_prefix("VmRSS:")?
                .split_whitespace()
                .next()?
                .parse()
                .ok()
        })
        .unwrap_or(0)
}

fn capture(uri: &str, n: u32, out: &Path) -> Result<()> {
    let p = packs();
    let ops = OperatorRegistry::with_builtins();
    let query = |db: &PersistentBackend,
                 op: &str,
                 hops: u32,
                 filter: bool,
                 root: u32|
     -> Result<ComputeResult> {
        let s = db.open_snapshot("main", None)?;
        let t = token(filter);
        let w = Default::default();
        let view = runtime::view::view(&*s, &p, &t, &w, &[])?;
        let result = ops.execute(
            &spec(op, hops, filter, None),
            &[(seed(root), None)],
            &view,
            &p,
            &mut ReadTracker::default(),
            &mut BudgetMeter::new(Default::default()),
        )?;
        assert!(result.complete && result.items.len() > 1);
        Ok(result)
    };
    let open = || PersistentBackend::open(uri, &p, vec![]);
    let mut db = open()?;
    db.benchmark_read_cache(262144.try_into()?)?;
    let mut phases = vec![];
    let start = rss_kib();
    let (result, trace) = cache_trace::capture(|| -> Result<ComputeResult> {
        let mut sample = |label: &str, op: &str, hops, filter, root| -> Result<ComputeResult> {
            let begin = graph_metrics().0;
            let result = query(&db, op, hops, filter, root)?;
            phases.push((
                label.to_owned(),
                cache_trace::position(),
                graph_metrics().0 - begin,
                result.items.len(),
                rss_kib(),
            ));
            Ok(result)
        };
        let expected = sample("path", "shortest_path", 4, true, 0)?;
        sample("bfs", "bfs", 4, false, 0)?;
        sample("propagate", "propagate", 4, true, 0)?;
        sample("a", "bfs", 3, true, 0)?;
        sample("b", "bfs", 3, true, n / 7 + 17)?;
        for i in 0..12u64 {
            let root = ((i + 1) * 2654435761 % u64::from(n)) as u32;
            sample(&format!("scan{i}"), "shortest_path", 4, true, root)?;
        }
        Ok(expected)
    });
    let expected = result?;
    assert_eq!(
        trace.blocks.len() as u64,
        phases.iter().map(|x| x.2).sum::<u64>()
    );
    drop(db);
    let mut db = open()?;
    db.benchmark_read_cache(2048.try_into()?)?;
    let mut check = String::new();
    for _ in 0..4 {
        let before = graph_metrics();
        let (r, p) = graph_profile(|| query(&db, "shortest_path", 4, true, 0));
        assert_eq!(r?, expected);
        let after = graph_metrics();
        check.push_str(&format!(
            "{},{},{},{}\n",
            after.0 - before.0,
            after.1 - before.1,
            p.cache_hits,
            p.evictions
        ));
    }
    fs::create_dir(out)?;
    fs::write(
        out.join("baseline.csv"),
        format!("misses,bytes,hits,evictions\n{check}"),
    )?;
    let mut f = BufWriter::new(fs::File::create(out.join("phases.csv"))?);
    writeln!(f, "phase,end,unique,results,rss_delta_kib")?;
    for (name, end, unique, count, rss) in phases {
        writeln!(
            f,
            "{name},{end},{unique},{count},{}",
            rss.saturating_sub(start)
        )?;
    }
    f.flush()?;
    let mut f = BufWriter::new(fs::File::create(out.join("blocks.csv"))?);
    writeln!(f, "class,items,encoded,load_ns")?;
    for b in &trace.blocks {
        writeln!(f, "{},{},{},{}", b.class, b.items, b.encoded, b.load_ns)?;
    }
    f.flush()?;
    let mut f = BufWriter::new(fs::File::create(out.join("paths.bin"))?);
    for id in &trace.accesses {
        f.write_all(&id.to_le_bytes())?;
    }
    f.flush()?;
    eprintln!(
        "{} blocks, {} accesses",
        trace.blocks.len(),
        trace.accesses.len()
    );
    Ok(())
}

fn main() -> Result<()> {
    let args: Vec<_> = std::env::args().collect();
    if args.len() == 4 && args[1] == "replay" {
        return replay::replay(Path::new(&args[2]), Path::new(&args[3]));
    }
    if args.len() == 4 && args[1] == "charge" {
        println!("{}", charge::charge(&args[2], args[3].parse()?)?);
        return Ok(());
    }
    if args.len() > 2 && args[1] == "calibrate" {
        let mut shapes = std::collections::BTreeSet::new();
        for dir in &args[2..] {
            for line in fs::read_to_string(Path::new(dir).join("blocks.csv"))?
                .lines()
                .skip(1)
            {
                let mut parts = line.split(',');
                shapes.insert((
                    parts.next().ok_or("class")?.to_owned(),
                    parts.next().ok_or("count")?.parse::<usize>()?,
                ));
            }
        }
        println!("class,items,payload");
        for (class, n) in shapes {
            let result = Command::new(std::env::current_exe()?)
                .arg("charge")
                .arg(&class)
                .arg(n.to_string())
                .output()?;
            if !result.status.success() {
                return Err(format!(
                    "calibration failed: {}",
                    String::from_utf8_lossy(&result.stderr)
                )
                .into());
            }
            let bytes = std::str::from_utf8(&result.stdout)?
                .trim()
                .parse::<usize>()?;
            println!("{class},{n},{bytes}");
        }
        return Ok(());
    }
    if args.len() != 4 && !(args.len() == 5 && args[4] == "live") {
        return Err(
            "bench_cache sqlite|blobdb N NEW_OUTPUT_DIRECTORY|--production|WEIGHTS.csv live".into(),
        );
    }
    let n: u32 = args[2].parse()?;
    if n < 10_000 {
        return Err("use at least 10000 nodes".into());
    }
    let path = Path::new(&args[3]);
    let production = args.len() == 4 && args[3] == "--production";
    if path.exists() && args.len() == 4 && !production {
        return Err("destination already exists".into());
    }
    // Build in a separate process to keep the allocator's high-water mark out
    // of observations on the freshly reopened store.
    if let Some(backend) = args[1].strip_prefix("build-") {
        if args.len() != 4 || !matches!(backend, "sqlite" | "blobdb") {
            return Err("invalid builder".into());
        }
        let db =
            PersistentBackend::open(&format!("{backend}:{}", path.display()), &packs(), vec![])?;
        return populate(
            &db,
            &Config {
                nodes: n,
                degree: 5,
                hub_edges: 0,
            },
            "regular",
        );
    }
    if !matches!(args[1].as_str(), "sqlite" | "blobdb") {
        return Err("expected sqlite or blobdb".into());
    }
    let tmp = tempfile::tempdir()?;
    let db = tmp.path().join("db");
    let built = Command::new(std::env::current_exe()?)
        .arg(format!("build-{}", args[1]))
        .arg(&args[2])
        .arg(&db)
        .status()?;
    if !built.success() {
        return Err(format!("build failed {built}").into());
    }
    let uri = format!("{}:{}", args[1], db.display());
    if production {
        live::production(&uri)
    } else if args.len() == 5 {
        live::run(&uri, n, path)
    } else {
        capture(&uri, n, path)
    }
}
