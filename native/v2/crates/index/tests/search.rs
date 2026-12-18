#![forbid(unsafe_code)]

use meanwhile_blueprint::AnalyzerKind::{CjkNgram, FuzzyTrigram, TokenBm25};
use meanwhile_index::{
    IndexEngine, IndexHit, IndexPageReader, IndexPages, SearchHit, SearchResult,
};
use meanwhile_model::{
    BudgetKind, BudgetLimit, BudgetMeter, EntityId, EntityRef, ErrorCode, Generation, KernelError,
    NodeId, ScopeId, Value,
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

fn insert(pages: &mut IndexPages, s: &str, generation: u64, id: &str, text: &str) {
    pages
        .partition_mut(scope(s), Generation(generation))
        .search
        .entry("body".into())
        .or_default()
        .upsert(node(s, id), text);
}

fn search(
    pages: &IndexPages,
    scopes: &[ScopeId],
    query: &str,
    limit: u32,
    scans: u64,
) -> (SearchResult, u64) {
    let snapshot = BTreeMap::from([(scope("a"), Generation(1)), (scope("b"), Generation(1))]);
    let mut budget = BudgetMeter::new(BudgetLimit {
        max_scans: scans,
        ..Default::default()
    });
    let result = IndexEngine::text_search(
        &pages.reader(&snapshot),
        scopes,
        "body",
        query,
        limit,
        &mut budget,
    )
    .unwrap();
    (result, budget.scans)
}

#[test]
fn analyzer_switches_and_literal_identifier_parts() {
    let mut pages = IndexPages::default();
    insert(
        &mut pages,
        "a",
        1,
        "1",
        "知识图谱 OrderService /api/v2/orders/refund BUG-1234",
    );
    let snapshot = BTreeMap::from([(scope("a"), Generation(1))]);
    let reader = pages.reader(&snapshot);
    let count = |k, q| {
        IndexEngine::text_search_with_analyzers(
            &reader,
            &[scope("a")],
            "body",
            q,
            &[k],
            10,
            &mut BudgetMeter::new(Default::default()),
        )
        .unwrap()
        .hits
        .len()
    };
    for q in [
        "service",
        "ORDERSERVICE",
        "refund",
        "/api/v2/orders/refund",
        "bug-1234",
        "1234",
    ] {
        assert_eq!(count(TokenBm25, q), 1, "{q}");
        assert_eq!(count(CjkNgram, q), 0);
    }
    assert_eq!(count(TokenBm25, "知识图谱"), 0);
    assert_eq!(count(CjkNgram, "知识图谱"), 1);
    assert_eq!(count(FuzzyTrigram, "serviec"), 1);
    assert_eq!(count(TokenBm25, "*:*"), 0);
}

#[test]
fn chinese_fuzzy_recall_and_trigram_typo_ranking() {
    let mut pages = IndexPages::default();
    for (id, text) in [
        ("1", "老单最近好像变了"),
        ("2", "老屋里"),
        ("3", "无关内容"),
        ("4", "compiler"),
        ("5", "compiled"),
    ] {
        insert(&mut pages, "a", 1, id, text);
    }
    let run = |q| search(&pages, &[scope("a")], q, 10, 100).0;
    let result = run("老单 变了");
    assert!(result.complete);
    assert_eq!(result.hits.len(), 2);
    assert_eq!(result.hits[0].entity, node("a", "1"));
    assert!(result.hits[0].score_micros > result.hits[1].score_micros);
    assert_eq!(run("单").hits[0].entity, node("a", "1"));
    let exact = run("COMPILER");
    let typo = run("compielr");
    assert!(typo.hits.iter().any(|h| h.entity == node("a", "4")));
    assert_eq!(exact.hits[0].entity, node("a", "4"));
    assert!(exact.hits[0].score_micros > typo.hits[0].score_micros);
}

#[test]
fn bm25_uses_authorized_corpus_including_nonmatching_documents() {
    let mut pages = IndexPages::default();
    insert(&mut pages, "a", 1, "one", "x");
    insert(&mut pages, "a", 1, "other", "y");
    insert(&mut pages, "b", 1, "many", "x x x");
    let (single, scans) = search(&pages, &[scope("a")], "x", 10, 3);
    assert_eq!(scans, 2);
    assert_eq!(single.hits[0].score_micros, 693147); // ln(2)
    let both = search(&pages, &[scope("a"), scope("b")], "x", 2, 5);
    // N=3, df=2, average length 5/3. BM25 k1=1.2, b=0.75.
    assert_eq!(
        both.0.hits,
        [
            SearchHit {
                entity: node("b", "many"),
                score_micros: 630493
            },
            SearchHit {
                entity: node("a", "one"),
                score_micros: 561961
            },
        ]
    );
    assert!(both.0.complete);
    assert_eq!(
        both,
        search(&pages, &[scope("b"), scope("a"), scope("b")], "X x", 2, 5)
    );
}

#[test]
fn ten_thousand_hidden_high_frequency_rows_cannot_change_hits_scores_or_work() {
    let mut pages = IndexPages::default();
    insert(&mut pages, "a", 1, "z", "老单变了");
    insert(&mut pages, "a", 1, "a", "老单变了");
    insert(&mut pages, "a", 1, "b", "其他文字");
    let run = |p: &IndexPages| search(p, &[scope("a")], "老单 变了", 10, 100);
    let before = run(&pages);
    assert!(before.0.complete);
    assert_eq!(before.0.hits[0].entity, node("a", "a"));
    assert_eq!(before.0.hits[1].entity, node("a", "z"));
    assert_eq!(before.1, 3);
    for i in 0..10_000 {
        insert(
            &mut pages,
            "b",
            1,
            &i.to_string(),
            "老单 变了 老单 变了 老单 变了",
        );
    }
    assert_eq!(before, run(&pages));
    assert_eq!(
        search(&pages, &[scope("a")], "老单 变了", 1, before.1)
            .0
            .hits,
        before.0.hits[..1]
    );
}

#[test]
fn generations_replacement_and_tombstones_isolate_documents() {
    let mut pages = IndexPages::default();
    insert(&mut pages, "a", 1, "row", "x");
    insert(&mut pages, "a", 2, "row", "y");
    let run = |pages: &IndexPages, q: &str| search(pages, &[scope("a")], q, 2, 10);
    let first = run(&pages, "x");
    assert_eq!(first.0.hits[0].score_micros, 287682);
    assert_eq!(run(&pages, "y").1, 1);
    insert(&mut pages, "a", 1, "row", "z z");
    assert!(run(&pages, "x").0.hits.is_empty());
    assert_eq!(run(&pages, "z").1, 1);
    let index = pages
        .partition_mut(scope("a"), Generation(1))
        .search
        .get_mut("body")
        .unwrap();
    index.remove(&node("a", "row"));
    assert!(index.entries().is_empty());
    assert!(run(&pages, "z").0.hits.is_empty());
    let snapshot = BTreeMap::from([(scope("a"), Generation(2))]);
    let reader = pages.reader(&snapshot);
    assert_eq!(
        reader.read_search_documents(&scope("a"), "body").unwrap(),
        [(node("a", "row"), "y".to_owned())]
    );
}

#[test]
fn input_bytes_must_cover_the_query_and_the_whole_visible_corpus() {
    let mut pages = IndexPages::default();
    insert(&mut pages, "a", 1, "1", "x");
    insert(&mut pages, "a", 1, "2", "字");
    let snapshot = BTreeMap::from([(scope("a"), Generation(1))]);
    for max_bytes in 0..=5 {
        let mut budget = BudgetMeter::new(BudgetLimit {
            max_bytes,
            ..Default::default()
        });
        let page = IndexEngine::text_search(
            &pages.reader(&snapshot),
            &[scope("a")],
            "body",
            "x",
            10,
            &mut budget,
        )
        .unwrap();
        assert_eq!(page.complete, max_bytes == 5);
        assert_eq!(page.hits.len(), usize::from(page.complete));
        assert_eq!(
            page.truncated_by,
            (max_bytes < 5).then_some(BudgetKind::Bytes)
        );
    }
}

#[test]
fn limits_budget_and_empty_queries_are_distinct() {
    let mut pages = IndexPages::default();
    insert(&mut pages, "a", 1, "a", "x y");
    insert(&mut pages, "a", 1, "b", "y");
    for (query, scopes) in [("...", vec![scope("a")]), ("x", vec![])] {
        let (empty, scans) = search(&pages, &scopes, query, 3, 0);
        assert!(empty.complete && empty.hits.is_empty());
        assert_eq!(scans, 0);
    }
    for max in 0..2 {
        let (partial, scans) = search(&pages, &[scope("a")], "x y", 10, max);
        assert_eq!(partial.truncated_by, Some(BudgetKind::Scans));
        assert!(!partial.complete);
        assert_eq!(scans, max);
        // Never publish scores from a partial corpus.
        assert!(partial.hits.is_empty());
    }
    for limit in 0..=2 {
        let (page, _) = search(&pages, &[scope("a")], "x y", limit, 5);
        assert_eq!(page.hits.len(), limit as usize);
        assert_eq!(page.complete, limit == 2);
        assert_eq!(page.truncated_by, None);
    }
}

struct ExternalReader {
    duplicate: bool,
}

impl IndexPageReader for ExternalReader {
    fn read_ordered_entries(
        &self,
        _: &ScopeId,
        _: &str,
        _: &[Value],
    ) -> Result<Vec<IndexHit>, KernelError> {
        unreachable!()
    }

    fn read_search_documents(
        &self,
        s: &ScopeId,
        name: &str,
    ) -> Result<Vec<(EntityRef, String)>, KernelError> {
        assert_eq!(s, &scope("a"));
        if name == "error" {
            return Err(KernelError::new(ErrorCode::InternalError, "reader"));
        }
        let mut rows = vec![
            (node("hidden", "x"), "x".into()),
            (node("a", "max"), "x".into()),
        ];
        if self.duplicate {
            rows.push((node("a", "max"), "y".into()));
        }
        Ok(rows)
    }
}

#[test]
fn reader_errors_duplicate_documents_and_misfiled_rows() {
    let run = |duplicate, index: &str| {
        let mut budget = BudgetMeter::new(BudgetLimit::default());
        let result = IndexEngine::text_search(
            &ExternalReader { duplicate },
            &[scope("a")],
            index,
            "x",
            10,
            &mut budget,
        );
        (result, budget.scans)
    };
    let (ok, scans) = run(false, "body");
    assert_eq!(scans, 1);
    assert_eq!(
        ok.unwrap().hits,
        [SearchHit {
            entity: node("a", "max"),
            score_micros: 287682
        }]
    );
    assert_eq!(
        run(true, "body").0.unwrap_err().code,
        ErrorCode::StorageCorrupt
    );
    assert_eq!(run(false, "error").0.unwrap_err().message, "reader");
}
