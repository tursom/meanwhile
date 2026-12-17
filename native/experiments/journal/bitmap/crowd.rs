//! D22: per-candidate old-tail budget. No partial audience or automatic retry.
use super::*;
use crate::settlement::MANIFEST;

const LIMIT: usize = 4096;
const EXHAUSTED: Error = Error::Invalid("receipt backfill budget exceeded");

impl Trial {
    pub(in crate::journal) fn count_header(&self, keys: usize) {
        self.stats.lock().unwrap().header_keys = keys;
    }

    pub(in crate::journal) fn count_tail(&self, keys: usize) {
        self.stats.lock().unwrap().tail_keys = keys;
    }

    pub(super) fn charge(&self, used: usize, start: u64) -> Result<usize> {
        let total = used
            .checked_add((start % WIDTH) as usize)
            .ok_or(EXHAUSTED)?;
        if self.legacy_limit.is_some_and(|limit| total > limit) {
            return Err(EXHAUSTED);
        }
        Ok(total)
    }
}

fn bounded(limit: usize) -> Trial {
    Trial {
        single: true,
        mixed: true,
        migrate_tail: true,
        legacy_limit: Some(limit),
        ..Trial::default()
    }
}

fn seed(mut db: Engine, n: usize, history: u64, varied: bool) -> Result<Engine> {
    let mut private = json!({"$serial":0});
    private[MANIFEST] = layers::FORMAT.into();
    private[layers::POLICY] = layers::witness::policy();
    let mut state = json!({"step":0,"story_id":"test","world_id":"test","schema_version":1,
        "world":{"elapsed_minutes":0},"tracking":{"turn":0},"graph":{"events":{}},"pending":[],
        "rewrites":{"projections":{}},"characters":{},"generations":{}});
    for i in 0..n {
        let who = format!("p{i:03}");
        state["characters"][&who] = json!({});
        state["generations"][format!("character:{who}")] =
            if varied { (1 + i % 7).into() } else { 1.into() };
    }
    db.request(json!({"op":"start","save_id":"crowd","state":state,"private":private}))?;
    let mut left = history;
    while left > 0 {
        let count = left.min(16);
        let (candidate, out) = crowd(&mut db, count, true, None)?;
        db.settle(candidate, out, false)?;
        left -= count;
    }
    Ok(db)
}

fn crowd(
    db: &mut Engine,
    count: u64,
    local: bool,
    trial: Option<Trial>,
) -> Result<(Candidate, Outcome)> {
    let (candidate, mut out) = prepare(db, count, local, trial)?;
    let people = out.state["characters"].as_object().unwrap();
    for delivery in &mut out.journal.as_mut().unwrap().deliveries {
        let sample = delivery.audience.remove("listener").unwrap();
        for who in people.keys() {
            let mut heard = sample.clone();
            heard["generation"] = out.state["generations"][format!("character:{who}")].clone();
            delivery.audience.insert(who.clone(), heard);
        }
    }
    Ok((candidate, out))
}

fn verify(db: &mut Engine, node: u64, n: usize, next: u64, origin: Option<u64>) -> Result<()> {
    let state = db.request(json!({"op":"read","node":node}))?;
    let people = object(&state["characters"])?;
    assert_eq!(people.len(), n);
    let mut keys = Vec::new();
    for who in people.keys() {
        let root = actor(&state, who)?;
        keys.push(format!("{root}observations/next"));
        keys.push(match origin {
            Some(start) => relative::page(&root, start, (next - 1 - start) / WIDTH),
            None => key(&root, next - 1),
        });
    }
    for part in keys.chunks(256) {
        let rows = db.request(json!({"op":"private_batch","node":node,"keys":part}))?;
        for pair in part.chunks_exact(2) {
            assert_eq!(rows[&pair[0]], next);
            let bytes = hex::decode(rows[&pair[1]].as_str().unwrap()).unwrap();
            let offset = ((next - 1 - origin.unwrap_or(0)) % WIDTH) as usize;
            assert_ne!(bytes[31 - offset / 8] & (1 << (offset % 8)), 0);
        }
    }
    Ok(())
}

#[test]
fn exact_cost_or_no_publication() -> Result<()> {
    for local in [true, false] {
        let mut db = seed(Engine::memory(), 4, 7, true)?;
        let info = db.request(json!({"op":"info"}))?;
        let original = snapshot(&mut db, 1)?;
        for preview in [true, false] {
            let trial = bounded(27);
            let (candidate, out) = crowd(&mut db, 2, local, Some(trial.clone()))?;
            assert!(matches!(
                db.settle(candidate, out, preview),
                Err(Error::Invalid("receipt backfill budget exceeded"))
            ));
            let stats = trial.stats.lock().unwrap();
            assert!(stats.writes.is_empty());
            assert_eq!(stats.tail_keys, 0);
            assert_eq!(db.request(json!({"op":"info"}))?, info);
            assert_eq!(snapshot(&mut db, 1)?, original);
            assert_eq!(
                db.request(json!({"op":"find_receipt","request_id":"batch2-2"}))?,
                Value::Null
            );
        }
        let trial = bounded(28);
        let (candidate, out) = crowd(&mut db, 2, local, Some(trial.clone()))?;
        db.settle(candidate, out, false)?;
        verify(&mut db, 2, 4, 9, None)?;
        if local {
            assert_eq!(trial.stats.lock().unwrap().legacy_reads, 28);
        }
        let (candidate, out) = crowd(&mut db, 1, local, Some(bounded(0)))?;
        db.settle(candidate, out, false)?;
        verify(&mut db, 3, 4, 10, None)?;
    }
    Ok(())
}

#[test]
fn worst_tail_budget_is_per_receiver_not_per_action() -> Result<()> {
    let trial = bounded(LIMIT);
    let mut used = 0;
    for _ in 0..16 {
        used = trial.charge(used, 511)?;
    }
    assert_eq!(used, 4080);
    assert!(trial.charge(used, 255).is_err());
    assert_eq!(trial.charge(used, 256)?, 4080);
    assert_eq!(trial.charge(used, 16)?, LIMIT);
    assert!(trial.charge(LIMIT, 1).is_err());
    Ok(())
}

#[cfg(all(target_os = "linux", feature = "sqlite"))]
mod bench {
    use super::*;
    use std::{env, fs, process::Command, time::Instant};
    use Mode::*;

    #[derive(Clone, Copy, PartialEq, serde::Serialize, serde::Deserialize)]
    enum Mode {
        Absolute,
        Steady,
        Relative,
        Incremental,
    }

    fn rss(field: &str) -> u64 {
        fs::read_to_string("/proc/self/status")
            .unwrap()
            .lines()
            .find_map(|line| line.strip_prefix(field))
            .unwrap()
            .split_whitespace()
            .next()
            .unwrap()
            .parse()
            .unwrap()
    }

    // A fresh process reads a disposable copy. Setup and verification do not
    // contribute to the timing; the parent owns all history generation.
    fn run(n: usize, history: u64, limit: usize, mode: Mode) -> Result<()> {
        let scratch = tempfile::tempdir()?;
        let path = scratch.path().join("sample.sqlite");
        fs::copy("seed.sqlite", &path)?;
        let mut db = Engine::sqlite(path, false)?;
        let trial = match mode {
            Relative => relative::trial(),
            Incremental => tail::trial(),
            _ => bounded(limit),
        };
        assert_eq!(trial.legacy_limit, Some(limit));
        let before = db.request(json!({"op":"info"}))?;
        let start_rss = rss("VmRSS:");
        let timer = Instant::now();
        let (candidate, out) = crowd(&mut db, 1, true, Some(trial.clone()))?;
        let result = db.settle(candidate, out, false);
        let ms = timer.elapsed().as_secs_f64() * 1000.;
        let peak = rss("VmHWM:");
        let stats = trial.stats.lock().unwrap();
        assert!(!stats.full);
        let expected = if mode != Absolute {
            0
        } else {
            n * (history % WIDTH) as usize
        };
        if expected > limit {
            assert!(matches!(
                result,
                Err(Error::Invalid("receipt backfill budget exceeded"))
            ));
            assert_eq!(stats.tail_keys, 0);
            assert_eq!(db.request(json!({"op":"info"}))?, before);
            let id = format!("batch{}-1", before["next"]);
            assert_eq!(
                db.request(json!({"op":"find_receipt","request_id":id}))?,
                Value::Null
            );
        } else {
            let node = number(&result?["result"]["node"])?;
            assert_eq!(stats.legacy_reads, expected);
            assert_eq!(stats.writes.len(), n);
            verify(
                &mut db,
                node,
                n,
                history + 1,
                matches!(mode, Relative | Incremental).then_some(history),
            )?;
        }
        let keys = stats.header_keys + stats.enrollment_reads.len() + stats.tail_keys;
        println!(
            "D22 {}",
            json!({"keys":keys,"old":stats.legacy_reads,"baseline_kib":start_rss,
            "peak_kib":peak,"ms":ms,"rejected":expected>limit})
        );
        Ok(())
    }

    fn measure(
        folder: &std::path::Path,
        n: usize,
        history: u64,
        limit: usize,
        mode: Mode,
        varied: bool,
    ) -> Result<()> {
        let mut samples = Vec::new();
        for _ in 0..3 {
            let result = Command::new(env::current_exe()?)
                .current_dir(folder)
                .args([
                    "--ignored",
                    "--exact",
                    "journal::bitmap::crowd::bench::measure_crowd",
                    "--nocapture",
                ])
                .env("D22_WORKER", json!([n, history, limit, mode]).to_string())
                .output()?;
            assert!(
                result.status.success(),
                "{} {}",
                String::from_utf8_lossy(&result.stdout),
                String::from_utf8_lossy(&result.stderr)
            );
            let stdout = String::from_utf8(result.stdout).unwrap();
            let line = stdout
                .lines()
                .find_map(|line| line.split_once("D22 ").map(|(_, data)| data))
                .unwrap();
            samples.push(serde_json::from_str::<Value>(line)?);
        }
        println!(
            "{}",
            json!({"n":n,"history":history,"limit":limit,"mode":mode,"varied":varied,"samples":samples})
        );
        Ok(())
    }

    #[test]
    #[ignore = "opt-in SQLite crowd benchmark; run in release mode"]
    fn measure_crowd() -> Result<()> {
        if let Ok(args) = env::var("D22_WORKER") {
            let (n, history, limit, mode) = serde_json::from_str(&args)?;
            return run(n, history, limit, mode);
        }
        for (n, history, varied) in [
            (1, 255, false),
            (16, 255, false),
            (100, 0, false),
            (100, 64, false),
            (100, 255, false),
            (100, 255, true),
        ] {
            let dir = tempfile::tempdir()?;
            let path = dir.path().join("seed.sqlite");
            let paired = n == 100 && history == 255 && !varied;
            let mut db = seed(
                Engine::sqlite(&path, true)?,
                n,
                if paired { 240 } else { history },
                varied,
            )?;
            if paired {
                drop(db);
                let control = tempfile::tempdir()?;
                let copy = control.path().join("seed.sqlite");
                fs::copy(&path, &copy)?;
                let mut previous = Engine::sqlite(copy, false)?;
                let (candidate, out) = crowd(&mut previous, 15, true, Some(bounded(240 * n)))?;
                previous.settle(candidate, out, false)?;
                drop(previous);
                measure(control.path(), n, history, LIMIT, Steady, varied)?;
                db = Engine::sqlite(&path, false)?;
                let (candidate, out) = crowd(&mut db, 15, true, None)?;
                db.settle(candidate, out, false)?;
            }
            drop(db);
            let exact = n * history as usize;
            measure(dir.path(), n, history, exact.max(LIMIT), Absolute, varied)?;
            measure(dir.path(), n, history, 0, Relative, varied)?;
            measure(dir.path(), n, history, 0, Incremental, varied)?;
            if exact > LIMIT {
                measure(dir.path(), n, history, LIMIT, Absolute, varied)?;
            }
            if paired {
                let mut db = Engine::sqlite(&path, false)?;
                let (candidate, out) = crowd(&mut db, 1, true, Some(bounded(exact)))?;
                db.settle(candidate, out, false)?;
                drop(db);
                measure(dir.path(), n, history + 1, LIMIT, Steady, varied)?;
            }
        }
        Ok(())
    }
}
