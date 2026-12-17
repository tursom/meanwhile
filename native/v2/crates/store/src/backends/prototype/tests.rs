use super::*;

const LINK: CompTypeId = CompTypeId(3);
const VARIANTS: [Layout; 9] = [
    Layout::FlatScatter,
    Layout::Hybrid,
    Layout::HybridOrdered,
    Layout::Slot,
    Layout::Split,
    Layout::Radix,
    Layout::Scatter,
    Layout::ScatterNodes,
    Layout::ScatterEdges,
];

fn node(id: &str) -> Node {
    Node {
        id: NodeId(id.into()),
        generation: Generation(1),
        components: Default::default(),
    }
}
fn link(id: &str, from: &str, to: &str) -> Edge {
    Edge {
        id: EdgeId(id.into()),
        src: node(from).id,
        dst: node(to).id,
        generation: Generation(2),
        components: [(LINK, Value::Int(7))].into(),
    }
}
fn build(layout: Layout, path: &str) -> Result<Trial> {
    Trial::build(
        layout,
        path,
        &CompiledPackSet::default(),
        ScopeId("fixture".into()),
        vec![node("b"), node("a")],
        vec![
            link("z", "a", "b"),
            link("m", "a", "a"),
            link("a", "b", "a"),
        ],
        LINK,
    )
}
fn verify(s: &dyn Snapshot, added: bool) -> Result<()> {
    let scope = ScopeId("fixture".into());
    let read = |id: &str, dir, comp| -> Result<Vec<String>> {
        let (items, more) = s.scan_adj(&scope, &node(id).id, dir, comp, 0)?;
        assert!(!more);
        for row in &items {
            assert!(row.comp_bitset.contains(LINK));
            let edge = s.read_edge_arc(&scope, &row.edge_id)?.unwrap();
            assert_eq!(edge.generation, row.generation);
            assert_eq!(
                row.peer,
                if edge.src == node(id).id {
                    edge.dst.clone()
                } else {
                    edge.src.clone()
                }
            );
            assert_eq!(s.read_node_arc(&scope, &row.peer)?.unwrap().id, row.peer);
        }
        Ok(items.into_iter().map(|row| row.edge_id.0).collect())
    };
    assert_eq!(
        read("a", Direction::Both, None)?,
        if added {
            vec!["a", "m", "x", "z"]
        } else {
            vec!["a", "m", "z"]
        }
    );
    assert_eq!(
        read("b", Direction::Incoming, Some(LINK))?,
        if added { vec!["x", "z"] } else { vec!["z"] }
    );
    assert!(read("b", Direction::Both, Some(CompTypeId(140)))?.is_empty());
    assert!(s
        .read_node(&ScopeId("unrelated".into()), &node("a").id)?
        .is_none());
    assert_eq!(s.read_edge(&scope, &EdgeId("x".into()))?.is_some(), added);
    Ok(())
}

#[test]
fn slot_ids_stay_private_and_snapshots_stay_pinned() -> Result<()> {
    for layout in VARIANTS {
        let mut trial = build(layout, "memory:trial")?;
        let old = trial.snapshot();
        verify(&*old, false)?;
        let edge = link("x", "a", "b");
        trial.append(edge.clone())?;
        assert!(trial.append(edge).is_err());
        assert!(trial.append(link("bad", "a", "missing")).is_err());
        assert_eq!(trial.snapshot().revision(), Revision(2));
        verify(&*old, false)?;
        verify(&*trial.snapshot(), true)?;
    }
    Ok(())
}

#[test]
fn field_replacement_only_changes_the_current_edge() -> Result<()> {
    for layout in [
        Layout::Radix,
        Layout::Scatter,
        Layout::Hybrid,
        Layout::HybridOrdered,
    ] {
        let mut trial = build(layout, "memory:fields")?;
        let scope = ScopeId("fixture".into());
        let old = trial.snapshot();
        let prev = link("z", "a", "b");
        let mut next = prev.clone();
        next.components.insert(LINK, Value::Int(99));
        trial.replace(next.clone())?;
        assert!(trial.replace(link("z", "a", "a")).is_err());
        assert!(trial.replace(link("other", "a", "b")).is_err());
        let head = trial.snapshot();
        assert_eq!(head.revision(), Revision(2));
        for (id, dir) in [("a", Direction::Outgoing), ("b", Direction::Incoming)] {
            assert_eq!(
                old.scan_adj(&scope, &node(id).id, dir, None, 0)?,
                head.scan_adj(&scope, &node(id).id, dir, None, 0)?
            );
        }
        assert_eq!(head.read_edge(&scope, &next.id)?, Some(next));
        assert_eq!(old.read_edge(&scope, &prev.id)?, Some(prev));
    }
    Ok(())
}

#[test]
#[cfg(feature = "sqlite")]
fn split_pages_preserve_reverse_lookup_and_self_loops_after_reopen() -> Result<()> {
    let tmp = tempfile::tempdir().unwrap();
    let uri = format!("sqlite:{}/db", tmp.path().display());
    let packs = CompiledPackSet::default();
    let scope = ScopeId("fixture".into());
    let make = |i: u32| {
        link(
            &format!("e{i:04}"),
            "a",
            if i.is_multiple_of(3) { "a" } else { "b" },
        )
    };
    let mut trial = Trial::build(
        Layout::Hybrid,
        &uri,
        &packs,
        scope.clone(),
        vec![node("a"), node("b")],
        (0..64).map(|i| make(i * 4)).collect(),
        LINK,
    )?;
    let pinned = trial.snapshot();
    // Insert between existing keys, including below a split separator.
    for i in (0..256).rev().filter(|i| i % 4 != 0) {
        trial.append(make(i))?;
    }
    let mut updated = make(77);
    updated.components.insert(LINK, Value::Int(9));
    trial.replace(updated.clone())?;
    assert_eq!(
        pinned
            .scan_adj(&scope, &node("a").id, Direction::Outgoing, None, 0)?
            .0
            .len(),
        64
    );
    assert!(pinned.read_edge(&scope, &updated.id)?.is_none());
    drop(trial);
    let reopened = Trial::reopen(&uri, &packs, None)?;
    for (id, dir) in [
        ("b", Direction::Incoming),
        ("a", Direction::Both),
        ("a", Direction::Outgoing),
    ] {
        let s = reopened.snapshot();
        let mut ids = vec![];
        for page in 0..=4 {
            let (rows, more) = s.scan_adj(&scope, &node(id).id, dir, Some(LINK), page)?;
            assert!(!more || rows.len() == 64);
            for row in rows {
                ids.push(row.edge_id);
            }
            if !more {
                break;
            }
        }
        let expected: Vec<_> = (0..256)
            .filter(|i| id == "a" || i % 3 != 0)
            .map(|i| make(i).id)
            .collect();
        assert_eq!(ids, expected);
        assert_eq!(s.read_edge(&scope, &updated.id)?, Some(updated.clone()));
    }
    let direct = reopened.snapshot();
    for i in 0..256 {
        let expected = if i == 77 { updated.clone() } else { make(i) };
        assert_eq!(direct.read_edge(&scope, &expected.id)?, Some(expected));
    }
    Ok(())
}

#[test]
#[cfg(feature = "sqlite")]
fn experimental_format_is_isolated_and_survives_cold_reads() -> Result<()> {
    let tmp = tempfile::tempdir().unwrap();
    let packs = CompiledPackSet::default();
    for layout in VARIANTS {
        let uri = format!("sqlite:{}/{layout:?}", tmp.path().display());
        let mut trial = build(layout, &uri)?;
        trial.append(link("x", "a", "b"))?;
        drop(trial);
        assert!(build(layout, &uri).is_err());
        assert!(
            matches!(PersistentBackend::open(&uri,&packs,vec![]),Err(e) if e.code==ErrorCode::VersionConflict)
        );
        let trial = Trial::reopen(&uri, &packs, None)?;
        let pinned = trial.snapshot();
        drop(trial);
        verify(&*pinned, true)?;
    }
    Ok(())
}
