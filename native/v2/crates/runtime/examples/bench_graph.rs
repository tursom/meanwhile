//! ADJ-01. See examples/README.md for the measurement boundaries.
#![forbid(unsafe_code)]

use meanwhile_blueprint::{CompiledPackSet, GraphOpSpec};
use meanwhile_compute::{OperatorRegistry, ReadTracker};
use meanwhile_model::*;
use meanwhile_runtime::EphemeralBatch;
use meanwhile_store::{graph_metrics, MemoryBackend, PersistentBackend, WorldStore};
use std::error::Error;
use std::time::Instant;

// Let rustc resolve view.rs and its children exactly as in the library.
#[allow(dead_code)]
#[path = "../src"]
mod runtime {
    pub(crate) mod view;
}
#[cfg(test)]
use meanwhile_runtime::AnchorEdge;

#[path = "bench_graph/fixture.rs"]
mod fixture;
#[path = "bench_graph/layouts.rs"]
mod layouts;
#[path = "bench_graph/scale.rs"]
mod scale;
use fixture::*;

type Result<T> = std::result::Result<T, Box<dyn Error>>;

#[derive(Default)]
struct Samples {
    latency: Vec<u64>,
    blocks: Vec<u64>,
    bytes: Vec<u64>,
    hamt: Vec<u64>,
    written: Vec<u64>,
    reopen: Vec<u64>,
}
impl Samples {
    fn measure<T>(&mut self, f: impl FnOnce() -> Result<T>) -> Result<T> {
        let before = graph_metrics();
        let start = Instant::now();
        let output = f()?;
        let elapsed = start.elapsed().as_nanos() as u64;
        let after = graph_metrics();
        self.latency.push(elapsed);
        self.blocks.push(after.0 - before.0);
        self.bytes.push(after.1 - before.1);
        self.hamt.push(after.2 - before.2);
        self.written.push(after.3 - before.3);
        Ok(output)
    }
    fn json(&self) -> String {
        let mut sorted = self.latency.clone();
        sorted.sort_unstable();
        let pct = |p: usize| sorted[(sorted.len() * p).div_ceil(100) - 1];
        format!(
            r#""p50_ns":{},"p95_ns":{},"latency_ns":{:?},"read_blocks":{:?},"read_bytes":{:?},"hamt_ns":{:?},"write_bytes":{:?},"reopen_ns":{:?}"#,
            pct(50),
            pct(95),
            self.latency,
            self.blocks,
            self.bytes,
            self.hamt,
            self.written,
            self.reopen
        )
    }
}

fn run(c: &Config, backend: &str, kind: &str, rows: &mut Vec<String>) -> Result<()> {
    let dir = tempfile::tempdir()?;
    let uri = format!("{backend}:{}", dir.path().join("db").display());
    let packs = packs();
    let registry = OperatorRegistry::with_builtins();
    let open = || -> Result<Box<dyn WorldStore>> {
        Ok(if backend == "memory" {
            Box::new(MemoryBackend::new(&packs, vec![]))
        } else {
            Box::new(PersistentBackend::open(&uri, &packs, vec![])?)
        })
    };
    let mut db = open()?;
    populate(&*db, c, kind)?;
    let mut read = |case: &str,
                    op: &str,
                    hops: u32,
                    guard: bool,
                    tags: bool,
                    primary,
                    root|
     -> Result<()> {
        let mut samples = Samples::default();
        let token = token(tags);
        let spec = spec(op, hops, guard, primary);
        let seeds = [(seed(root), None)];
        let mut expected = None;
        let cold = case == "cold";
        let warmup = if cold { 0 } else { c.warmup };
        for i in 0..(warmup + c.samples) {
            if cold && backend != "memory" {
                // Release the old handle before reopening the same RocksDB path.
                drop(std::mem::replace(
                    &mut db,
                    Box::new(MemoryBackend::new(&packs, vec![])),
                ));
                let start = Instant::now();
                db = open()?;
                samples.reopen.push(start.elapsed().as_nanos() as u64);
            }
            let query = || -> Result<ComputeResult> {
                let snapshot = db.open_snapshot("main", None)?;
                let working = Default::default();
                let view = runtime::view::view(&*snapshot, &packs, &token, &working, &[])?;
                Ok(registry.execute(
                    &spec,
                    &seeds,
                    &view,
                    &packs,
                    &mut ReadTracker::default(),
                    &mut BudgetMeter::new(Default::default()),
                )?)
            };
            let result = if i < warmup {
                query()?
            } else {
                samples.measure(query)?
            };
            if !result.complete || result.items.len() < 2 {
                return Err(format!(
                    "{case}/{op}: incomplete or empty traversal {:?}",
                    result.truncated_by
                )
                .into());
            }
            if &result != expected.get_or_insert_with(|| result.clone()) {
                return Err("unstable traversal".into());
            }
        }
        let items = expected.unwrap().items;
        let depth = items.iter().map(|h| h.depth).max().unwrap();
        let name = if cold && backend == "memory" {
            "fresh_snapshot"
        } else {
            case
        };
        rows.push(format!(r#"{{"backend":"{backend}","case":"{name}","op":"{op}","hops":{hops},"guard":{guard},"allowed_tags":{tags},"hits":{},"depth":{depth},{}}}"#,items.len(),samples.json()));
        Ok(())
    };
    match kind {
        "regular" => {
            if c.wants("cold") {
                for h in [1, 2] {
                    read("cold", "bfs", h, false, false, None, 0)?;
                }
            }
            if c.wants("hot") {
                for op in ["bfs", "shortest_path", "propagate"] {
                    for guard in [false, true] {
                        for tags in [false, true] {
                            read("hot", op, c.hops, guard, tags, None, 0)?;
                        }
                    }
                }
            }
        }
        "mixed" => {
            read("mixed_all", "bfs", 2, false, false, None, 0)?;
            read("mixed_primary", "bfs", 2, false, false, Some(PLAIN), 0)?;
        }
        "hub" => {
            read("ordinary", "bfs", 1, false, false, None, 0)?;
            read("hub_bucket", "bfs", 1, false, false, Some(LINK), c.nodes)?;
            let mut samples = Samples::default();
            let mut rev = db.open_snapshot("main", None)?.revision();
            for _ in 0..c.samples {
                let (changes, receipt) = insertion(c, rev.0);
                rev = samples.measure(|| Ok(db.commit("main", rev, changes, receipt)?))?;
            }
            rows.push(format!(
                r#"{{"backend":"{backend}","case":"hub_write","op":"put_edge",{}}}"#,
                samples.json()
            ));
        }
        _ => unreachable!(),
    }
    Ok(())
}

fn main() -> Result<()> {
    let c = Config::parse()?;
    let mut rows = vec![];
    for backend in ["memory", "sqlite", "blobdb"] {
        if c.backend != "all" && c.backend != backend {
            continue;
        }
        if let Some(layout) = c.layout.as_deref() {
            if c.scenario == "hybrid" {
                layouts::hybrid::run(&c, backend, layout, &mut rows)?;
            } else {
                layouts::run(&c, backend, layout, &mut rows)?;
            }
            continue;
        }
        if c.scenario == "scale" {
            scale::run(&c, backend, &mut rows)?;
            continue;
        }
        if c.wants("cold") || c.wants("hot") {
            run(&c, backend, "regular", &mut rows)?;
        }
        for kind in ["mixed", "hub"] {
            if c.wants(kind) {
                run(&c, backend, kind, &mut rows)?;
            }
        }
    }
    let rss = std::fs::read_to_string("/proc/self/status")
        .ok()
        .and_then(|s| {
            s.lines()
                .find_map(|l| l.strip_prefix("VmHWM:"))?
                .split_whitespace()
                .next()?
                .parse::<u64>()
                .ok()
        });
    println!(
        r#"{{"nodes":{},"degree":{},"hub_edges":{},"samples":{},"warmup":{},"peak_rss_kib":{},"results":[{}]}}"#,
        c.nodes,
        c.degree,
        c.hub_edges,
        c.samples,
        c.warmup,
        rss.map_or("null".into(), |v| v.to_string()),
        rows.join(",\n")
    );
    Ok(())
}

struct Config {
    backend: String,
    scenario: String,
    layout: Option<String>,
    append_rounds: Option<u32>,
    nodes: u32,
    degree: u32,
    hub_edges: u32,
    hops: u32,
    samples: u32,
    warmup: u32,
    cache_generation: Option<std::num::NonZeroUsize>,
}

impl Config {
    fn parse() -> Result<Self> {
        let mut c = Self {
            backend: "all".into(),
            scenario: "all".into(),
            layout: None,
            append_rounds: None,
            nodes: 10_000,
            degree: 5,
            hub_edges: 20_000,
            hops: 3,
            samples: 10,
            warmup: 1,
            cache_generation: None,
        };
        let mut args = std::env::args().skip(1);
        while let Some(key) = args.next() {
            if key == "--help" {
                println!("bench_graph [--backend all|memory|sqlite|blobdb] [--scenario all|cold|hot|mixed|hub|scale|layouts|hybrid] [--nodes 10000] [--degree 5] [--hub-edges 20000] [--hops 3] [--samples 10] [--warmup 1] [--cache-generation 2048]\nlayouts and hybrid require one backend and one layout and always measure four hops.\nlayouts --layout base|slot|split|radix|scatter|scatter-nodes|scatter-edges\nhybrid --layout base|radix|scatter|flat-scatter|hybrid|hybrid-ordered [--append-rounds 4] (32 sources per round, 0 skips appends, 32 replacements always)");
                std::process::exit(0);
            }
            let value = args
                .next()
                .ok_or_else(|| format!("missing value for {key}"))?;
            match key.as_str() {
                "--backend" if matches!(value.as_str(), "all" | "memory" | "sqlite" | "blobdb") => {
                    c.backend = value
                }
                "--scenario"
                    if matches!(
                        value.as_str(),
                        "all" | "hot" | "cold" | "mixed" | "hub" | "scale" | "layouts" | "hybrid"
                    ) =>
                {
                    c.scenario = value
                }
                "--layout" => c.layout = Some(value),
                "--append-rounds" => c.append_rounds = Some(value.parse()?),
                "--nodes" => c.nodes = value.parse()?,
                "--degree" => c.degree = value.parse()?,
                "--hub-edges" => c.hub_edges = value.parse()?,
                "--hops" => c.hops = value.parse()?,
                "--samples" => c.samples = value.parse()?,
                "--warmup" => c.warmup = value.parse()?,
                "--cache-generation" => c.cache_generation = Some(value.parse()?),
                _ => return Err(format!("invalid option {key} {value}").into()),
            }
        }
        if c.append_rounds.is_some() && c.scenario != "hybrid" {
            return Err("--append-rounds requires --scenario hybrid".into());
        }
        if matches!(c.scenario.as_str(), "layouts" | "hybrid") {
            if c.backend == "all" || c.layout.is_none() {
                return Err(
                    format!("{} requires a single --backend and --layout", c.scenario).into(),
                );
            }
        } else if c.layout.is_some() {
            return Err("--layout requires --scenario layouts or hybrid".into());
        }
        if c.cache_generation.is_some()
            && (!matches!(c.scenario.as_str(), "scale" | "layouts" | "hybrid")
                || c.backend == "memory")
        {
            return Err(
                "--cache-generation requires scale, layouts or hybrid with a persistent backend"
                    .into(),
            );
        }
        if c.samples == 0
            || c.degree == 0
            || c.nodes <= c.degree
            || c.hub_edges < 2
            || c.hops == 0
            || c.warmup == 0
        {
            return Err(
                "require samples,warmup,hops >= 1, nodes > degree >= 1, hub-edges >= 2".into(),
            );
        }
        Ok(c)
    }
    fn wants(&self, scenario: &str) -> bool {
        self.scenario == "all" || self.scenario == scenario
    }
}
