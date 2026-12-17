#![forbid(unsafe_code)]

use meanwhile_index::{
    Bound::{self, *},
    IndexEngine, IndexHit, IndexPageReader, IndexPages, OrderedIndex,
};
use meanwhile_model::{
    BudgetKind, BudgetLimit, BudgetMeter, EntityId, EntityRef, ErrorCode, Generation, KernelError,
    NodeId, ScopeId,
    Value::{self, Int},
};
use std::collections::BTreeMap;

fn scope(s: &str) -> ScopeId {
    ScopeId(s.into())
}

fn node(s: &str, id: &str) -> EntityRef {
    EntityRef::Persistent {
        scope: scope(s),
        id: EntityId::Node(NodeId(id.into())),
    }
}

fn budget(scans: u64) -> BudgetMeter {
    BudgetMeter::new(BudgetLimit {
        max_scans: scans,
        ..Default::default()
    })
}

#[test]
fn replacement_is_atomic_and_keys_include_an_explicit_entity_column() {
    let mut index = OrderedIndex::new(vec!["p".into(), "k".into(), "entity_id".into()]);
    let fields = |p, k| BTreeMap::from([("p".into(), Int(p)), ("k".into(), Int(k))]);
    let id = node("a", "id");
    index.upsert(id.clone(), &fields(1, 3)).unwrap();
    index.upsert(id.clone(), &fields(2, 7)).unwrap();
    assert!(index.entries(&[Int(1)]).is_empty());
    let err = index.upsert(id.clone(), &BTreeMap::new()).unwrap_err();
    assert_eq!(err.code, ErrorCode::SchemaInvalid);
    assert_eq!(
        index.entries(&[]),
        [IndexHit {
            entity: id.clone(),
            sort_key: vec![Int(2), Int(7), Value::Ref(id.clone())]
        }]
    );
    index.remove(&id);
    assert!(index.entries(&[]).is_empty());
}

#[test]
fn ordered_bounds_and_merge_match_a_sorted_reference_for_every_page_size() {
    let mut pages = IndexPages::default();
    let mut all = Vec::new();
    for s in ["a", "b", "hidden"] {
        let partition = pages.partition_mut(scope(s), Generation(2));
        let mut index = OrderedIndex::new(vec!["p".into(), "k".into()]);
        for (id, p, k) in [
            ("z", 1, 0),
            ("a", 1, 0),
            ("m", 1, -1),
            ("b", 1, 1),
            ("c", 2, 0),
        ] {
            index
                .upsert(
                    node(s, id),
                    &BTreeMap::from([("k".into(), Int(k)), ("p".into(), Int(p))]),
                )
                .unwrap();
            if s != "hidden" && p == 1 {
                all.push((k, node(s, id)));
            }
        }
        partition.ordered.insert("idx".into(), index);
    }
    all.sort();
    let generations = BTreeMap::from([
        (scope("a"), Generation(2)),
        (scope("b"), Generation(2)),
        (scope("hidden"), Generation(2)),
    ]);
    let reader = pages.reader(&generations);
    let scopes = [scope("b"), scope("a"), scope("b")];
    let bounds = [
        Unbounded,
        Included(Int(-1)),
        Excluded(Int(-1)),
        Included(Int(0)),
        Excluded(Int(0)),
        Included(Int(1)),
        Excluded(Int(1)),
    ];
    for lo in &bounds {
        for hi in &bounds {
            let expected: Vec<_> = all
                .iter()
                .filter(|(k, _)| {
                    let v = &Int(*k);
                    let above = match lo {
                        Included(x) => v >= x,
                        Excluded(x) => v > x,
                        Unbounded => true,
                    };
                    let below = match hi {
                        Included(x) => v <= x,
                        Excluded(x) => v < x,
                        Unbounded => true,
                    };
                    above && below
                })
                .map(|(k, id)| IndexHit {
                    entity: id.clone(),
                    sort_key: vec![Int(1), Int(*k)],
                })
                .collect();
            let first = IndexEngine::index_min(
                &reader,
                &scopes,
                "idx",
                &[Int(1)],
                lo.clone(),
                hi.clone(),
                &mut budget(2),
            )
            .unwrap();
            assert_eq!(first.as_ref(), expected.first());
            for limit in 0..=9 {
                let page = IndexEngine::index_range(
                    &reader,
                    &scopes,
                    "idx",
                    &[Int(1)],
                    lo.clone(),
                    hi.clone(),
                    limit,
                    &mut budget(8),
                )
                .unwrap();
                assert_eq!(page.hits, expected[..expected.len().min(limit as usize)]);
                assert_eq!(page.complete, expected.len() <= limit as usize);
                assert_eq!(page.truncated_by, None);
            }
        }
    }
}

// Deliberately return unsorted, over-inclusive pages. A foreign row must
// not enter a result or consume a scan, even if the reader misfiles it.
struct Reader;

impl IndexPageReader for Reader {
    fn read_search_postings(
        &self,
        _: &ScopeId,
        _: &str,
        _: &str,
    ) -> Result<Vec<(EntityRef, u32)>, KernelError> {
        unreachable!()
    }

    fn read_ordered_entries(
        &self,
        s: &ScopeId,
        name: &str,
        _: &[Value],
    ) -> Result<Vec<IndexHit>, KernelError> {
        if name == "error" {
            return Err(KernelError::new(ErrorCode::InternalError, "reader"));
        }
        assert!(matches!(s.0.as_str(), "a" | "b"));
        Ok(vec![
            IndexHit {
                entity: node(&s.0, "later"),
                sort_key: vec![Int(1), Int(9)],
            },
            IndexHit {
                entity: node("hidden", "wrong"),
                sort_key: vec![Int(1), Int(1)],
            },
            IndexHit {
                entity: node(&s.0, "prefix"),
                sort_key: vec![Int(1)],
            },
            IndexHit {
                entity: node(&s.0, "earlier"),
                sort_key: vec![Int(1), Int(4)],
            },
            IndexHit {
                entity: node(&s.0, "before"),
                sort_key: vec![Int(0), Int(1)],
            },
        ])
    }
}

#[test]
fn budgets_preserve_only_proven_global_prefixes_and_minimum_fails_closed() {
    let scopes = [scope("a"), scope("b")];
    let min = |n| {
        IndexEngine::index_min(
            &Reader,
            &scopes,
            "idx",
            &[Int(1)],
            Excluded(Int(0)),
            Included(Int(4)),
            &mut budget(n),
        )
    };
    assert_eq!(min(1).unwrap_err().code, ErrorCode::BudgetExceeded);
    assert_eq!(min(2).unwrap().unwrap().entity, node("a", "earlier"));
    for n in 0..=4 {
        let mut meter = budget(n);
        let result = IndexEngine::index_range(
            &Reader,
            &scopes,
            "idx",
            &[Int(1)],
            Included(Int(0)),
            Unbounded,
            10,
            &mut meter,
        )
        .unwrap();
        assert_eq!(meter.scans, n);
        assert_eq!(result.complete, n == 4);
        assert_eq!(result.truncated_by, (n < 4).then_some(BudgetKind::Scans));
        let ordered = [
            node("a", "earlier"),
            node("b", "earlier"),
            node("a", "later"),
            node("b", "later"),
        ];
        let len = [0, 0, 1, 2, 4][n as usize];
        assert_eq!(
            result
                .hits
                .into_iter()
                .map(|h| h.entity)
                .collect::<Vec<_>>(),
            ordered[..len]
        );
    }
}

#[test]
fn empty_partitions_full_keys_and_reader_errors() {
    let run = |scopes: &[ScopeId], name, prefix: &[Value], hi: Bound| {
        IndexEngine::index_range(
            &Reader,
            scopes,
            name,
            prefix,
            Unbounded,
            hi,
            5,
            &mut budget(10),
        )
    };
    let scopes = [scope("a")];
    assert!(run(&[], "error", &[], Unbounded).unwrap().complete);
    assert_eq!(
        run(&scopes, "error", &[], Unbounded).unwrap_err().message,
        "reader"
    );
    let page = run(&scopes, "idx", &[Int(1), Int(9)], Unbounded).unwrap();
    assert!(page.complete);
    assert_eq!(page.hits[0].entity, node("a", "later"));
    assert!(run(&scopes, "idx", &[Int(1), Int(9)], Included(Int(10)))
        .unwrap()
        .hits
        .is_empty());
    assert_eq!(
        run(&scopes, "idx", &[], Excluded(Int(1)))
            .unwrap()
            .hits
            .len(),
        1
    );
}
