use super::*;
use crate::storage::{Rows, Visitor};

// Fail the test on any range scan or point lookup of an unrelated reference.
// This also catches accidentally assembling an info response on the write path.
struct Guarded<'a> {
    data: &'a mut dyn Records,
    metadata: Vec<(Vec<u8>, usize)>,
}

impl Records for Guarded<'_> {
    fn scan(&self, _: Scan<'_>, _: &mut Visitor<'_>) -> Result<()> {
        panic!("unexpected range scan during a point operation");
    }

    fn get(&self, key: &[u8]) -> Result<Option<Vec<u8>>> {
        if matches!(key.first(), Some(b'F' | b'T')) {
            assert!(matches!(key, b"Fmain" | b"Tmark"));
        }
        self.data.get(key)
    }

    fn put(&mut self, key: &[u8], bytes: &[u8]) -> Result<()> {
        if matches!(key.first(), Some(b'C' | b'F' | b'T')) {
            self.metadata.push((key.to_vec(), bytes.len()));
        }
        self.data.put(key, bytes)
    }
}

#[test]
fn commit_does_not_walk_or_rewrite_unrelated_refs() -> Result<()> {
    for extra in [0, 1_000, 10_000] {
        let mut db = Rows::new();
        let mut plans = PlanCache::default();
        let initial = json!({"op":"start", "save_id":"test", "state":{}});
        let mut info = execute(&mut db, serde_json::from_value(initial)?, &mut plans)?;
        info["tags"]["mark"] = json!(0);
        for i in 0..extra {
            let label = format!("ref-{i:05}");
            info["branches"][&label] = json!({"head":0,"revision":0});
            info["tags"][&label] = json!(0);
        }
        db.remove(b"Fmain".as_slice());
        let catalog: Catalog = serde_json::from_value(info)?;
        catalog.persist(&mut db)?;
        let mut tx = Guarded {
            data: &mut db,
            metadata: vec![],
        };
        let query = json!({"op":"catalog","tag":"mark"});
        let small = execute(&mut tx, serde_json::from_value(query)?, &mut plans)?;
        assert_eq!(small["branch_count"], extra + 1);
        assert_eq!(small["tag_count"], extra + 1);
        let commit = json!({"op":"commit","turn":{"branch":"main","request_id":"first",
            "expected":{"head":0,"revision":0}}});
        execute(&mut tx, serde_json::from_value(commit)?, &mut plans)?;
        assert_eq!(tx.metadata.len(), 2);
        assert_eq!(tx.metadata[0].0, b"Fmain");
        assert_eq!(tx.metadata[1].0, b"C");
        let bytes = tx.metadata.iter().map(|(_, n)| n).sum::<usize>();
        assert!(bytes < 512);
        let logical = Catalog::load(&db)?.info(&db)?;
        let inline = encode(META, &logical)?.len();
        println!(
            "{} branches and tags: inline C = {inline} B, split F+C = {bytes} B",
            extra + 1
        );
    }
    Ok(())
}
