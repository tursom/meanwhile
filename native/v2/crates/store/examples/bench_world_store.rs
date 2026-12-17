//! Linux worker for bench_world_store_v2.py. One process, one fresh store.
#![forbid(unsafe_code)]

use meanwhile_blueprint::CompiledPackSet;
use meanwhile_model::{CompTypeId, Generation, Hash32, Node, NodeId, Revision, ScopeId, Value};
use meanwhile_store::{PatchOp, PersistentBackend, Receipt, ScopedChangeSet, WorldStore};
use sha2::{Digest, Sha256};
use std::env;
use std::error::Error;
use std::fs;
use std::io::{self, Read};
#[cfg(unix)]
use std::os::unix::fs::MetadataExt;
use std::path::Path;
use std::time::Instant;

const PAGE: CompTypeId = CompTypeId(0);
const POSE: CompTypeId = CompTypeId(1);
const STEP: CompTypeId = CompTypeId(2);

fn bytes<const N: usize>(input: &mut impl Read) -> io::Result<[u8; N]> {
    let mut buf = [0; N];
    input.read_exact(&mut buf)?;
    Ok(buf)
}

fn number(input: &mut impl Read) -> io::Result<u32> {
    Ok(u32::from_le_bytes(bytes(input)?))
}

fn string(input: &mut impl Read) -> io::Result<Value> {
    let mut buf = vec![0; number(input)? as usize];
    input.read_exact(&mut buf)?;
    String::from_utf8(buf)
        .map(Value::Str)
        .map_err(|e| io::Error::new(io::ErrorKind::InvalidData, e))
}

fn turn(input: &mut impl Read, scope: &ScopeId, i: u32) -> io::Result<(ScopedChangeSet, Receipt)> {
    let request_digest = Hash32(bytes(input)?);
    let page = string(input)?;
    let rendered = string(input)?;
    let text = string(input)?;
    let n = Value::Int(i.into());
    let put = |id: &str, components| PatchOp::PutNode {
        scope: scope.clone(),
        node: Node {
            id: NodeId(id.into()),
            generation: Generation(1),
            components,
        },
    };
    let changes = ScopedChangeSet {
        patches: vec![
            put("page", [(PAGE, page)].into()),
            put("pose", [(POSE, n.clone()), (STEP, n.clone())].into()),
            PatchOp::PutAudit {
                key: "last".into(),
                value: n.clone(),
            },
        ],
        outbox: vec![],
    };
    let receipt = Receipt {
        request_id: i.to_string(),
        request_digest,
        revision: Revision(i.into()),
        payload: Value::Map(
            [
                ("rendered".into(), rendered),
                ("text".into(), text),
                ("node".into(), n.clone()),
                ("step".into(), n.clone()),
                ("branch".into(), Value::Str("main".into())),
                ("revision".into(), n),
            ]
            .into(),
        ),
    };
    Ok((changes, receipt))
}

fn counter(path: &str, name: &str) -> io::Result<u64> {
    fs::read_to_string(path)?
        .lines()
        .find_map(|line| line.strip_prefix(name))
        .and_then(|v| v.split_whitespace().next()?.parse().ok())
        .ok_or_else(|| io::Error::other(format!("missing {name} in {path}")))
}

fn allocated(dir: &Path) -> io::Result<u64> {
    let mut total = 0;
    for entry in fs::read_dir(dir)? {
        let entry = entry?;
        let kind = entry.file_type()?;
        if kind.is_dir() {
            total += allocated(&entry.path())?;
        } else if kind.is_file() {
            #[cfg(unix)]
            {
                total += entry.metadata()?.blocks() * 512;
            }
            #[cfg(not(unix))]
            return Err(io::Error::other("Linux I/O counters required"));
        }
    }
    Ok(total)
}

fn main() -> Result<(), Box<dyn Error>> {
    let args: Vec<_> = env::args().collect();
    if args.len() != 3 || !matches!(args[1].as_str(), "sqlite" | "blobdb") {
        return Err("use bench_world_store_v2.py to supply backend, directory and fixture".into());
    }
    let root = Path::new(&args[2]);
    if !root.is_absolute() || fs::read_dir(root)?.next().is_some() {
        return Err("expected an empty private directory with an absolute path".into());
    }
    let uri = format!("{}:{}", args[1], root.join("slot").display());
    let packs = CompiledPackSet::default();
    let scope = ScopeId("test".into());
    let page_id = NodeId("page".into());
    let mut input = io::stdin().lock();
    let count = number(&mut input)?;
    let reads = number(&mut input)?;
    assert!(count > 0 && reads > 0);
    let mut writes_ns = Vec::with_capacity(count as usize);
    let mut reads_ns = Vec::with_capacity(reads as usize);
    let mut last = None;
    let db = PersistentBackend::open(&uri, &packs, vec![])?;
    let start_bytes = counter("/proc/self/io", "write_bytes:")?;
    for i in 1..=count {
        let (changes, receipt) = turn(&mut input, &scope, i)?;
        if i == count {
            last = Some(receipt.clone());
        }
        let start = Instant::now();
        let rev = db.commit("main", Revision((i - 1).into()), changes, receipt)?;
        writes_ns.push(start.elapsed().as_nanos());
        assert_eq!(rev, Revision(i.into()));
    }
    // WorldStore exposes no explicit LSM flush. Include backend destruction.
    let start = Instant::now();
    drop(db);
    let close_ms = start.elapsed().as_secs_f64() * 1000.0;
    let closed_bytes = counter("/proc/self/io", "write_bytes:")?;
    let process_write_bytes = closed_bytes - start_bytes;
    let allocated_bytes = allocated(root)?;

    let start = Instant::now();
    let db = PersistentBackend::open(&uri, &packs, vec![])?;
    let head = db.open_snapshot("main", None)?.revision();
    let reopen_ms = start.elapsed().as_secs_f64() * 1000.0;
    assert_eq!(head, Revision(count.into()));
    let before_reads = counter("/proc/self/io", "read_bytes:")?;
    for _ in 0..reads {
        let i = number(&mut input)?;
        let expected: [u8; 32] = bytes(&mut input)?;
        let rev = Revision(i.into());
        let start = Instant::now();
        let snapshot = db.open_snapshot("main", Some(rev))?;
        let node = snapshot.read_node(&scope, &page_id)?;
        reads_ns.push(start.elapsed().as_nanos());
        assert_eq!(snapshot.revision(), rev);
        let node = node.ok_or("missing historical page")?;
        let Value::Str(page) = &node.components[&PAGE] else {
            return Err("invalid historical page type".into());
        };
        let actual: [u8; 32] = Sha256::digest(page.as_bytes()).into();
        assert_eq!(actual, expected, "page mismatch at revision {i}");
    }
    let process_read_bytes = counter("/proc/self/io", "read_bytes:")? - before_reads;
    assert_eq!(db.get_receipt(&count.to_string())?, last);
    let snapshot = db.open_snapshot("main", None)?;
    let pose = snapshot
        .read_node(&scope, &NodeId("pose".into()))?
        .ok_or("missing pose")?;
    assert_eq!(pose.components[&POSE], Value::Int(count.into()));
    assert_eq!(pose.components[&STEP], Value::Int(count.into()));
    assert_eq!(snapshot.read_audit("last")?, Some(Value::Int(count.into())));
    drop(snapshot);
    drop(db);
    let post_close_write_bytes = counter("/proc/self/io", "write_bytes:")? - closed_bytes;
    let peak_rss_kib = counter("/proc/self/status", "VmHWM:")?;
    println!(
        r#"{{"writes_ns":{writes_ns:?},"reads_ns":{reads_ns:?},
        "process_write_bytes":{process_write_bytes},"allocated_bytes":{allocated_bytes},
        "process_read_bytes":{process_read_bytes},"post_close_write_bytes":{post_close_write_bytes},
        "peak_rss_kib":{peak_rss_kib},"flush_close_ms":{close_ms:.2},"reopen_ms":{reopen_ms:.2}}}"#
    );
    Ok(())
}
