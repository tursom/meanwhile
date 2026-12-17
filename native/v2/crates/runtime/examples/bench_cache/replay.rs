use super::{
    policy::{Cache, Policy},
    *,
};
use cache_trace::PATH_START;
use std::{collections::BTreeMap, time::Instant};

struct Work {
    paths: BTreeMap<String, Vec<u32>>,
    payload: Vec<usize>,
    encoded: Vec<u64>,
    cost: Vec<u64>,
}

impl Work {
    fn read(dir: &Path, calibration: &Path) -> Result<Self> {
        let mut weights = BTreeMap::new();
        for row in fs::read_to_string(calibration)?.lines().skip(1) {
            let (key, bytes) = row.rsplit_once(',').ok_or("invalid calibration")?;
            weights.insert(key.to_owned(), bytes.parse::<usize>()?);
        }
        let mut payload = vec![];
        let mut encoded = vec![];
        let text = fs::read_to_string(dir.join("blocks.csv"))?;
        let mut shapes = vec![];
        let mut times: BTreeMap<&str, Vec<u64>> = BTreeMap::new();
        for row in text.lines().skip(1) {
            let (prefix, ns) = row.rsplit_once(',').ok_or("invalid time")?;
            let (shape, bytes) = prefix.rsplit_once(',').ok_or("invalid block")?;
            shapes.push(shape);
            times.entry(shape).or_default().push(ns.parse()?);
            payload.push(*weights.get(shape).ok_or("missing shape")?);
            encoded.push(bytes.parse()?);
        }
        for sample in times.values_mut() {
            sample.sort_unstable();
        }
        let cost = shapes
            .iter()
            .map(|key| {
                let sample = &times[key];
                sample[sample.len() / 2]
            })
            .collect();
        let raw = fs::read(dir.join("paths.bin"))?;
        let mut paths = BTreeMap::new();
        let mut start = 0;
        for line in fs::read_to_string(dir.join("phases.csv"))?.lines().skip(1) {
            let mut fields = line.split(',');
            let name = fields.next().ok_or("invalid phase")?;
            let end = fields
                .next()
                .ok_or("invalid end")?
                .parse::<usize>()?
                .checked_mul(4)
                .ok_or("overflow")?;
            let ids: Vec<_> = raw
                .get(start..end)
                .ok_or("invalid range")?
                .as_chunks::<4>()
                .0
                .iter()
                .map(|x| u32::from_le_bytes(*x))
                .collect();
            if !ids.first().is_some_and(|x| x & PATH_START != 0)
                || ids
                    .iter()
                    .any(|x| (x & !PATH_START) as usize >= payload.len())
            {
                return Err("invalid path".into());
            }
            paths.insert(name.into(), ids);
            start = end;
        }
        if start != raw.len() {
            return Err("invalid trace length".into());
        }
        Ok(Self {
            paths,
            payload,
            encoded,
            cost,
        })
    }
}

#[derive(Default)]
struct Stats {
    accesses: u64,
    misses: u64,
    hits: u64,
    bytes: u64,
    reload_ns: u64,
    evictions: u64,
    inspected: u64,
    elapsed: u128,
}
impl Stats {
    fn run(&mut self, c: &mut Cache, work: &Work, ids: &[u32]) {
        let start = Instant::now();
        let before = (c.evictions, c.inspected);
        self.accesses += ids.len() as u64;
        // A miss replays the prefix once in a KV transaction. Count logical
        // accesses separately from successful probe hits for baseline parity.
        let mut probe = true;
        let mut first = 0;
        let mut i = 0;
        while i < ids.len() {
            let raw = ids[i];
            if raw & PATH_START != 0 {
                first = i;
                probe = true;
            }
            let id = raw & !PATH_START;
            if c.touch(id) {
                self.hits += 1;
            } else {
                if probe {
                    probe = false;
                    for &prev in &ids[first..i] {
                        self.fetch(c, work, prev & !PATH_START);
                    }
                }
                self.miss(c, work, id);
            }
            i += 1;
        }
        self.elapsed += start.elapsed().as_nanos();
        self.evictions += c.evictions - before.0;
        self.inspected += c.inspected - before.1;
    }
    fn fetch(&mut self, c: &mut Cache, work: &Work, id: u32) {
        if c.touch(id) {
            self.hits += 1;
        } else {
            self.miss(c, work, id);
        }
    }
    fn miss(&mut self, c: &mut Cache, work: &Work, id: u32) {
        self.misses += 1;
        self.bytes += work.encoded[id as usize];
        self.reload_ns += work.cost[id as usize];
        c.insert(id);
    }
}

fn verify(dir: &Path, w: &Work) -> Result<()> {
    let weights = vec![1; w.payload.len()];
    let mut cache = Cache::new(Policy::Dual, 4096, &weights);
    let baseline = fs::read_to_string(dir.join("baseline.csv"))?;
    assert_eq!(baseline.lines().count(), 5);
    for line in baseline.lines().skip(1) {
        let mut s = Stats::default();
        s.run(&mut cache, w, &w.paths["path"]);
        assert_eq!(
            format!("{},{},{},{}", s.misses, s.bytes, s.hits, s.evictions),
            line,
            "4096-block baseline mismatch"
        );
    }
    Ok(())
}

pub(super) fn replay(dir: &Path, calibration: &Path) -> Result<()> {
    let w = Work::read(dir, calibration)?;
    verify(dir, &w)?;
    let mib = 1024 * 1024;
    println!("policy,mib,phase,round,accesses,misses,probe_inclusive_hits,read_bytes,load_proxy_ns,evictions,inspected,used,entries,metadata,peak_bytes,peak_entries,replay_ns");
    for kind in [Policy::Dual, Policy::Lru, Policy::Clock, Policy::Multi] {
        let weights: Vec<_> = w.payload.iter().map(|v| v + kind.overhead()).collect();
        for budget in [16, 32, 64, 128, 256, 512] {
            let new = || Cache::new(kind, budget * mib, &weights);
            let run = |c: &mut Cache, phase: &str, round: usize, ids: &[u32]| {
                let mut s = Stats::default();
                s.run(c, &w, ids);
                println!(
                    "{kind:?},{budget},{phase},{round},{},{},{},{},{},{},{},{},{},{},{},{},{}",
                    s.accesses,
                    s.misses,
                    s.hits,
                    s.bytes,
                    s.reload_ns,
                    s.evictions,
                    s.inspected,
                    c.used,
                    c.count,
                    c.count * kind.overhead(),
                    c.peak,
                    c.peak_count,
                    s.elapsed
                );
            };
            for key in ["path", "bfs", "propagate"] {
                let mut c = new();
                for i in 0..6 {
                    run(&mut c, key, i, &w.paths[key]);
                }
            }
            // The small hot set is <16 MiB. Distinguish a single disruptive
            // scan, repeated scanning and the cost of a genuine phase change.
            let mut c = new();
            for i in 0..4 {
                run(&mut c, "prime", i, &w.paths["a"]);
            }
            for i in 0..12 {
                run(&mut c, "scan", i, &w.paths[&format!("scan{i}")]);
                run(&mut c, "after_scan", i, &w.paths["a"]);
                for j in 0..3 {
                    run(&mut c, "recover", 3 * i + j, &w.paths["a"]);
                }
            }
            let mut c = new();
            for i in 0..4 {
                run(&mut c, "before_switch", i, &w.paths["a"]);
            }
            for i in 0..6 {
                run(&mut c, "switch", i, &w.paths["b"]);
            }
            for i in 0..4 {
                run(&mut c, "return", i, &w.paths["a"]);
            }
            // Interleave small interactive queries with broad scans at path
            // boundaries. No synthetic CAS IDs or modified path fragments.
            let mut c = new();
            let mut i = 0;
            for r in 0..12 {
                let scan = &w.paths[&format!("scan{r}")];
                let mut start = 0;
                while start < scan.len() {
                    let mut end = (start + 1024).min(scan.len());
                    while end < scan.len() && scan[end] & PATH_START == 0 {
                        end += 1;
                    }
                    run(&mut c, "stream", i, &scan[start..end]);
                    run(
                        &mut c,
                        "interactive",
                        i,
                        &w.paths[if i % 5 == 4 { "b" } else { "a" }],
                    );
                    start = end;
                    i += 1;
                }
            }
        }
    }
    Ok(())
}
