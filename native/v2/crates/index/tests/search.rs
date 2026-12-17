#![forbid(unsafe_code)]

use meanwhile_blueprint::AnalyzerKind::{CjkNgram, FuzzyTrigram, TokenBm25};
use meanwhile_index::{
    postings, postings_with_analyzers, IndexEngine, IndexHit, IndexPageReader, IndexPages,
    SearchHit, SearchResult,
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
fn posting_protocol_counts_lexical_length_and_preserves_boundaries() {
    let terms = postings("AbC ABC 老单，老单 日本語 한글 𠀀");
    assert_eq!(terms["dl"], 12);
    for term in ["w:abc", "t:^ab", "t:abc", "t:bc$", "b:老单", "c:单"] {
        assert_eq!(terms[term], 2, "{term}");
    }
    for term in ["b:日本", "b:本語", "b:한글", "c:𠀀"] {
        assert_eq!(terms[term], 1);
    }
    assert!(!terms.contains_key("b:单老"));
    assert!(!terms.contains_key("b:单日"));
    assert!(postings(" \t，...!").is_empty());
    assert_eq!(postings("dl")["w:dl"], 1);
}

#[test]
fn enabled_analyzers_control_frequencies_boundaries_and_document_length() {
    let analyze = |kinds: &[_]| postings_with_analyzers("中Ab文 ab x", kinds);
    assert_eq!(
        analyze(&[TokenBm25]),
        BTreeMap::from([("dl".into(), 3), ("w:ab".into(), 2), ("w:x".into(), 1),])
    );
    assert_eq!(
        analyze(&[FuzzyTrigram]),
        BTreeMap::from([("dl".into(), 2), ("t:^ab".into(), 2), ("t:ab$".into(), 2),])
    );
    assert_eq!(
        analyze(&[CjkNgram]),
        BTreeMap::from([("dl".into(), 2), ("c:中".into(), 1), ("c:文".into(), 1),])
    );
    assert_eq!(analyze(&[TokenBm25, FuzzyTrigram, TokenBm25])["dl"], 3);
    assert_eq!(
        analyze(&[TokenBm25, CjkNgram, FuzzyTrigram]),
        postings("中Ab文 ab x")
    );
    assert!(postings_with_analyzers("x", &[FuzzyTrigram]).is_empty());
    assert!(postings_with_analyzers("中文", &[TokenBm25]).is_empty());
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
    assert_eq!(scans, 3);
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
    assert_eq!(before.1, 15);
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
fn generations_replacement_and_tombstones_move_lengths_with_terms() {
    let mut pages = IndexPages::default();
    insert(&mut pages, "a", 1, "row", "x");
    insert(&mut pages, "a", 2, "row", "y");
    let run = |pages: &IndexPages, q: &str| search(pages, &[scope("a")], q, 2, 10);
    let first = run(&pages, "x");
    assert_eq!(first.0.hits[0].score_micros, 287682);
    assert_eq!(run(&pages, "y").1, 0);
    insert(&mut pages, "a", 1, "row", "z z");
    assert!(run(&pages, "x").0.hits.is_empty());
    assert_eq!(run(&pages, "z").1, 2);
    let index = pages
        .partition_mut(scope("a"), Generation(1))
        .search
        .get_mut("body")
        .unwrap();
    index.remove(&node("a", "row"));
    assert!(index.entries("dl").is_empty());
    assert!(run(&pages, "z").0.hits.is_empty());
    let snapshot = BTreeMap::from([(scope("a"), Generation(2))]);
    let reader = pages.reader(&snapshot);
    assert_eq!(
        reader
            .read_search_postings(&scope("a"), "body", "w:y")
            .unwrap(),
        [(node("a", "row"), 1)]
    );
}

#[test]
fn limits_budget_and_empty_queries_are_distinct() {
    let mut pages = IndexPages::default();
    insert(&mut pages, "a", 1, "a", "x y");
    insert(&mut pages, "a", 1, "b", "y");
    for (query, scopes) in [
        ("...", vec![scope("a")]),
        ("q", vec![scope("a")]),
        ("x", vec![]),
    ] {
        let (empty, scans) = search(&pages, &scopes, query, 3, 0);
        assert!(empty.complete && empty.hits.is_empty());
        assert_eq!(scans, 0);
    }
    for max in 0..5 {
        let (partial, scans) = search(&pages, &[scope("a")], "x y", 10, max);
        assert_eq!(partial.truncated_by, Some(BudgetKind::Scans));
        assert!(!partial.complete);
        assert_eq!(scans, max);
        // Never publish scores using partially scanned length or df lists.
        assert_eq!(partial.hits.len(), usize::from(max >= 3));
    }
    for limit in 0..=2 {
        let (page, _) = search(&pages, &[scope("a")], "x y", limit, 5);
        assert_eq!(page.hits.len(), limit as usize);
        assert_eq!(page.complete, limit == 2);
        assert_eq!(page.truncated_by, None);
    }
}

struct ExternalReader {
    missing_length: bool,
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

    fn read_search_postings(
        &self,
        s: &ScopeId,
        name: &str,
        term: &str,
    ) -> Result<Vec<(EntityRef, u32)>, KernelError> {
        assert_eq!(s, &scope("a"));
        assert_eq!(name, "body");
        if term == "w:e" {
            return Err(KernelError::new(ErrorCode::InternalError, "reader"));
        }
        let mut rows = vec![(node("hidden", "x"), u32::MAX)];
        if term != "dl" || !self.missing_length {
            rows.push((node("a", "max"), u32::MAX));
        }
        Ok(rows)
    }
}

#[test]
fn reader_errors_missing_lengths_and_misfiled_rows() {
    let run = |missing_length, q: &str| {
        let mut budget = BudgetMeter::new(BudgetLimit::default());
        let result = IndexEngine::text_search(
            &ExternalReader { missing_length },
            &[scope("a")],
            "body",
            q,
            10,
            &mut budget,
        );
        (result, budget.scans)
    };
    let (ok, scans) = run(false, "x");
    assert_eq!(scans, 2);
    assert_eq!(
        ok.unwrap().hits,
        [SearchHit {
            entity: node("a", "max"),
            score_micros: 632901
        }]
    );
    assert_eq!(
        run(true, "x").0.unwrap_err().code,
        ErrorCode::StorageCorrupt
    );
    assert_eq!(run(false, "e").0.unwrap_err().message, "reader");
}
