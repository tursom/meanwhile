//! Integrated BlobDB on synthetic, private databases. See BLOB_GC.md.
#![cfg(feature = "lsm")]

#[path = "../src/storage/lsm/blob_options.rs"]
mod blob_options;

use meanwhile_codec::{address, decode_at, encode};
use meanwhile_native::{Engine, LsmKind};
use rocksdb::{
    statistics::Ticker, BottommostLevelCompaction, CompactOptions, DBCompressionType, Options,
    WaitForCompactOptions, WriteBatch, WriteOptions, DB,
};
use serde_json::{json, Value};
use std::{env, fs, path::Path, process::Command};

const SLOTS: usize = 64;
const HOT: usize = 3;
const SIZE: usize = 8192;

// Reproducible data that remains large after the native codec's zlib pass.
fn bytes(id: usize) -> [u8; SIZE] {
    let mut state = (id as u64 + 1).wrapping_mul(0x9e3779b97f4a7c15);
    let mut data = [0; SIZE];
    for chunk in data.chunks_exact_mut(8) {
        state ^= state << 13;
        state ^= state >> 7;
        state ^= state << 17;
        chunk.copy_from_slice(&state.to_le_bytes());
    }
    data
}

fn history(id: usize) -> Value {
    Value::String(hex::encode(bytes(id)))
}

#[derive(Clone, Copy, Debug, PartialEq)]
enum Policy {
    Default,
    AgeOnly,
    Threshold,
}

fn options(create: bool, gc: Policy) -> Options {
    let mut opts = Options::default();
    opts.create_if_missing(create);
    opts.set_error_if_exists(create);
    opts.set_compression_type(DBCompressionType::None);
    opts.set_write_buffer_size(16 << 20);
    opts.set_enable_blob_files(true);
    opts.set_min_blob_size(4096);
    match gc {
        Policy::Default => (),
        Policy::AgeOnly => opts.set_enable_blob_gc(true),
        Policy::Threshold => blob_options::configure_blob_gc(&mut opts),
    }
    opts.enable_statistics();
    opts
}

// N records stand in for immutable history roots. Every B key remains reachable.
fn write_round(db: &DB, round: usize, hot: usize) -> usize {
    let mut write = WriteOptions::default();
    write.set_sync(true);
    let mut cas_bytes = 0;
    for slot in 0..SLOTS {
        let id = round * SLOTS + slot;
        let block = encode(1, &history(id)).unwrap();
        assert!(block.len() >= 4096);
        cas_bytes += block.len();
        let mut key = [b'B'; 33];
        key[1..].copy_from_slice(&address(&block).unwrap());
        let mut batch = WriteBatch::default();
        batch.put(format!("N{id:08}"), key);
        batch.put(key, block);
        for lane in 0..hot {
            batch.put(format!("H{slot:02}/{lane}"), bytes(id * HOT + lane));
        }
        db.write_opt(batch, &write).unwrap();
    }
    // Separate generations before overwriting, so old values really reach blob files.
    db.flush().unwrap();
    cas_bytes
}

fn verify(db: &DB, rounds: usize, hot: usize) {
    for id in 0..rounds * SLOTS {
        let key = db.get(format!("N{id:08}")).unwrap().unwrap();
        assert_eq!(key[0], b'B');
        let block = db.get(&key).unwrap().unwrap();
        let (kind, value) = decode_at(&key[1..], &block).unwrap();
        assert!(kind == 1 && value == history(id), "bad CAS at {id}");
    }
    for slot in 0..SLOTS {
        let id = (rounds - 1) * SLOTS + slot;
        for lane in 0..hot {
            let key = format!("H{slot:02}/{lane}");
            let actual = db.get(&key).unwrap().unwrap();
            assert!(actual == bytes(id * HOT + lane), "bad hot key {key}");
        }
    }
}

fn blob_bytes(path: &Path) -> u64 {
    fs::read_dir(path)
        .unwrap()
        .map(Result::unwrap)
        .filter(|f| f.path().extension().is_some_and(|e| e == "blob"))
        .map(|f| f.metadata().unwrap().len())
        .sum()
}

fn measure(db: &DB, opts: &Options, path: &Path, phase: &str) -> u64 {
    let mut wait = WaitForCompactOptions::default();
    wait.set_timeout(60_000_000);
    db.wait_for_compact(&wait).unwrap();
    let prop = |name| db.property_int_value(name).unwrap().unwrap();
    assert_eq!(prop("rocksdb.background-errors"), 0);
    let garbage = prop("rocksdb.live-blob-file-garbage-size");
    let live = prop("rocksdb.live-blob-file-size");
    assert!(live > garbage);
    println!(
        "{phase} files={} live={live} garbage={garbage} disk={} moved={} moved_bytes={} compact_write={}",
        prop("rocksdb.num-blob-files"), blob_bytes(path),
        opts.get_ticker_count(Ticker::BlobDbGcNumKeysRelocated),
        opts.get_ticker_count(Ticker::BlobDbGcBytesRelocated),
        opts.get_ticker_count(Ticker::CompactWriteBytes),
    );
    garbage
}

fn exercise(gc: Policy, hot: usize, rounds: usize) -> u64 {
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("db");
    let opts = options(true, gc);
    let db = DB::open(&opts, &path).unwrap();
    println!("gc={gc:?} hot={hot} rounds={rounds}");
    let mut cas_bytes = 0;
    for round in 0..rounds {
        cas_bytes += write_round(&db, round, hot);
        if (round + 1) % 32 == 0 && round + 1 < rounds {
            measure(&db, &opts, &path, &format!("round={}", round + 1));
        }
    }
    let hot_bytes = SLOTS * hot * SIZE;
    println!(
        "cas={cas_bytes} hot_live={hot_bytes} superseded={}",
        (rounds - 1) * hot_bytes
    );
    let background = measure(&db, &opts, &path, "background");
    let written = opts.get_ticker_count(Ticker::CompactWriteBytes);
    assert!(written > 0);
    let moved = opts.get_ticker_count(Ticker::BlobDbGcNumKeysRelocated);
    assert_eq!(moved > 0, gc != Policy::Default);
    verify(&db, rounds, hot);

    let mut compact = CompactOptions::default();
    compact.set_bottommost_level_compaction(BottommostLevelCompaction::Force);
    db.compact_range_opt::<&[u8], &[u8]>(None, None, &compact);
    let forced = measure(&db, &opts, &path, "forced");
    assert!(opts.get_ticker_count(Ticker::CompactWriteBytes) > written);
    if hot == 0 {
        assert_eq!((background, forced), (0, 0));
    } else if gc == Policy::Default {
        assert!(forced >= ((rounds - 1) * hot_bytes) as u64);
    }
    verify(&db, rounds, hot);
    drop(db);

    let opts = options(false, gc);
    let db = DB::open(&opts, &path).unwrap();
    let reopened = measure(&db, &opts, &path, "reopen");
    if hot == 0 {
        assert_eq!(reopened, 0);
    }
    verify(&db, rounds, hot);
    background
}

#[test]
#[ignore = "sustained sync writes and full history checks; see BLOB_GC.md"]
fn mixed_files_and_live_history() {
    let rounds = env::var("BLOB_GC_ROUNDS").map_or(128, |v| v.parse().unwrap());
    assert!(rounds >= 32);
    let default_garbage = exercise(Policy::Default, HOT, rounds);
    for gc in [Policy::AgeOnly, Policy::Threshold] {
        assert!(exercise(gc, HOT, rounds) < default_garbage);
    }
    exercise(Policy::Default, 0, rounds);
    exercise(Policy::Threshold, 0, rounds);
}

// Separate from the new host's staged transactions. Keep earlier CAS blocks
// on disk, then exit with the last synchronous batch still in the WAL.
#[test]
fn direct_writer_exit() {
    if env::var_os("BLOB_GC_CHILD").is_some() {
        let mut db = Engine::lsm("slot", true, LsmKind::BlobDb).unwrap();
        db.request(json!({"op":"start","save_id":"gc","state":{"step":0,"data":history(0)}}))
            .unwrap();
        for id in 1..=16 {
            if id == 16 {
                db.flush_lsm().unwrap();
            }
            db.request(json!({"op":"commit","turn":{
                "branch":"main","expected":{"head":id-1,"revision":id-1},
                "request_id":format!("r{id}"),
                "edits":[{"op":"set","path":["data"],"value":history(id)}]
            }}))
            .unwrap();
        }
        std::process::exit(91);
    }
    let temp = tempfile::tempdir().unwrap();
    let status = Command::new(env::current_exe().unwrap())
        .args(["--exact", "direct_writer_exit"])
        .env("BLOB_GC_CHILD", "1")
        .current_dir(temp.path())
        .status()
        .unwrap();
    assert_eq!(status.code(), Some(91));
    let path = temp.path().join("slot");
    assert!(blob_bytes(&path.join("data")) > 0);
    let mut db = Engine::lsm(path, false, LsmKind::BlobDb).unwrap();
    assert_eq!(db.request(json!({"op":"check_timeline"})).unwrap(), 17);
    assert_eq!(
        db.request(json!({"op":"info"})).unwrap()["branches"]["main"],
        json!({"head":16,"revision":16})
    );
    for id in 0..=16 {
        let data = db
            .request(json!({"op":"read","node":id,"path":["data"]}))
            .unwrap();
        assert!(data == history(id), "bad recovered node {id}");
        if id > 0 {
            let receipt = db
                .request(json!({"op":"receipt","request_id":format!("r{id}")}))
                .unwrap();
            assert_eq!(receipt["node"], id);
        }
    }
}
