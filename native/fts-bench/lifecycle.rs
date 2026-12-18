use crate::{corpus, Mode};
use jieba_rs::Jieba;
use std::{fs, time::Instant};
use tantivy::collector::{Count, TopDocs};
use tantivy::query::{BooleanQuery, ConstScoreQuery, TermQuery};
use tantivy::schema::{Field, IndexRecordOption, Schema, FAST, INDEXED, TEXT};
use tantivy::tokenizer::{PreTokenizedString, TextAnalyzer, TokenizerManager};
use tantivy::{doc, Index, IndexWriter, ReloadPolicy, Result, Searcher, Term};

struct Data {
    schema: Schema,
    id: Field,
    scope: Field,
    body: Field,
    jieba: Jieba,
    default: TextAnalyzer,
}

impl Data {
    fn new() -> Self {
        let mut schema = Schema::builder();
        let id = schema.add_u64_field("id", INDEXED | FAST);
        let scope = schema.add_u64_field("scope", INDEXED);
        let body = schema.add_text_field("body", TEXT);
        Self {
            schema: schema.build(),
            id,
            scope,
            body,
            jieba: Jieba::new(),
            default: TokenizerManager::default().get("default").unwrap(),
        }
    }

    fn add(&mut self, w: &IndexWriter, id: u64, scope: u64, text: String) -> Result<()> {
        let tokens = Mode::Search.tokens(&text, &self.jieba, &mut self.default);
        w.add_document(doc!(self.id => id, self.scope => scope, self.body => PreTokenizedString {text, tokens}))?;
        Ok(())
    }

    fn count(&self, s: &Searcher, token: &str) -> Result<usize> {
        s.search(
            &TermQuery::new(
                Term::from_field_text(self.body, token),
                IndexRecordOption::Basic,
            ),
            &Count,
        )
    }

    fn visible(&self, text: BooleanQuery, scope: u64) -> BooleanQuery {
        let acl = TermQuery::new(
            Term::from_field_u64(self.scope, scope),
            IndexRecordOption::Basic,
        );
        BooleanQuery::intersection(vec![
            Box::new(text),
            Box::new(ConstScoreQuery::new(Box::new(acl), 0.0)),
        ])
    }
}

fn memory(stage: &str) {
    if let Ok(status) = fs::read_to_string("/proc/self/status") {
        let mib = |key: &str| {
            status
                .lines()
                .find_map(|l| l.strip_prefix(key))
                .and_then(|s| s.split_whitespace().next()?.parse::<f64>().ok())
                .unwrap_or(0.)
                / 1024.
        };
        println!(
            "{stage}: RSS={:.1} MiB peak={:.1} MiB",
            mib("VmRSS:"),
            mib("VmHWM:")
        );
    }
}

fn report(label: &str, mut samples: Vec<f64>) {
    samples.sort_unstable_by(f64::total_cmp);
    let p = |n| samples[samples.len() * n / 100 - 1];
    println!("{label}: p50={:.3} p95={:.3} ms", p(50), p(95));
}

fn query_cost(data: &Data, s: &Searcher) -> Result<()> {
    let text = BooleanQuery::new_multiterms_query(
        ["退款", "订单"]
            .map(|t| Term::from_field_text(data.body, t))
            .to_vec(),
    );
    let filtered = data.visible(text.clone(), 0);
    for (name, q) in [("global", text), ("scope0", filtered)] {
        let mut samples = vec![];
        for i in 0..=100 {
            let start = Instant::now();
            let hits = s.search(&q, &TopDocs::with_limit(10).order_by_score())?;
            let ms = start.elapsed().as_secs_f64() * 1000.;
            if i == 0 {
                println!("{name} candidates={}", s.search(&q, &Count)?);
                for (_, address) in hits {
                    let id = s
                        .segment_reader(address.segment_ord)
                        .fast_fields()
                        .u64("id")?
                        .first(address.doc_id)
                        .unwrap();
                    if name == "scope0" {
                        assert_eq!(id % 64, 0);
                    }
                }
            } else {
                samples.push(ms);
            }
        }
        report(name, samples);
    }
    Ok(())
}

fn changes(data: &mut Data, index: &Index, n: u64) -> Result<()> {
    let mut w: IndexWriter = index.writer_with_num_threads(1, 32_000_000)?;
    let reader = index
        .reader_builder()
        .reload_policy(ReloadPolicy::Manual)
        .try_into()?;
    let frozen = reader.searcher();
    w.delete_term(Term::from_field_u64(data.id, 0));
    data.add(&w, 0, 0, "mainversion".into())?;
    w.commit()?;
    assert_eq!(data.count(&reader.searcher(), "mainversion")?, 0);
    reader.reload()?;
    assert_eq!(data.count(&reader.searcher(), "mainversion")?, 1);
    for batch in [1, 100] {
        let mut timings = [vec![], vec![], vec![]];
        for _ in 0..20 {
            for (op, samples) in timings.iter_mut().enumerate() {
                let start = Instant::now();
                for id in n..n + batch {
                    if op != 0 {
                        w.delete_term(Term::from_field_u64(data.id, id));
                    }
                    if op != 2 {
                        let marker = ["freshrecord", "changedrecord"][op];
                        data.add(
                            &w,
                            id,
                            id % 64,
                            format!("BUG-{id} 退款接口请求超时，重建索引并核对金额。{marker}"),
                        )?;
                    }
                }
                w.commit()?;
                reader.reload()?;
                samples.push(start.elapsed().as_secs_f64() * 1000.);
                let s = reader.searcher();
                let live = if op == 2 { 0 } else { batch };
                assert_eq!(s.num_docs(), n + live);
                assert_eq!(
                    data.count(&s, "freshrecord")?,
                    if op == 0 { batch as usize } else { 0 }
                );
                assert_eq!(
                    data.count(&s, "changedrecord")?,
                    if op == 1 { batch as usize } else { 0 }
                );
            }
        }
        for (name, times) in ["add", "replace", "delete"].into_iter().zip(timings) {
            report(&format!("batch={batch} {name}"), times);
        }
    }
    w.wait_merging_threads()?;
    assert_eq!(data.count(&frozen, "baseversion")?, 1);
    assert_eq!(data.count(&frozen, "mainversion")?, 0);
    Ok(())
}

pub fn run(n: usize) -> Result<()> {
    assert!(n >= 1000);
    memory("start");
    let mut data = Data::new();
    memory("jieba");
    let dir = tempfile::tempdir()?;
    let fork = tempfile::tempdir()?;
    let index = Index::create_in_dir(dir.path(), data.schema.clone())?;
    let start = Instant::now();
    let mut w: IndexWriter = index.writer_with_num_threads(1, 128_000_000)?;
    data.add(&w, 0, 0, "baseversion".into())?;
    for (i, text) in corpus::background(n - 1).enumerate() {
        let id = i as u64 + 1;
        data.add(&w, id, id % 64, text)?;
    }
    w.commit()?;
    w.wait_merging_threads()?;
    println!("n={n} build={:.3}s", start.elapsed().as_secs_f64());
    memory("built");
    query_cost(&data, &index.reader()?.searcher())?;
    memory("queried");
    // A full directory copy is safe here only because all writes and merges stopped.
    let start = Instant::now();
    let mut bytes = 0;
    for entry in fs::read_dir(dir.path())? {
        let entry = entry?;
        bytes += fs::copy(entry.path(), fork.path().join(entry.file_name()))?;
    }
    println!(
        "fork copy={:.2}MiB {:.2}ms",
        bytes as f64 / 1048576.,
        start.elapsed().as_secs_f64() * 1000.
    );
    changes(&mut data, &index, n as u64)?;
    drop(index);
    let branch = Index::open_in_dir(fork.path())?;
    let mut w: IndexWriter = branch.writer_with_num_threads(1, 32_000_000)?;
    w.delete_term(Term::from_field_u64(data.id, 0));
    data.add(&w, 0, 0, "forkversion".into())?;
    w.commit()?;
    w.wait_merging_threads()?;
    drop(branch);
    for (path, expected) in [(dir.path(), "mainversion"), (fork.path(), "forkversion")] {
        let s = Index::open_in_dir(path)?.reader()?.searcher();
        assert_eq!(s.num_docs(), n as u64);
        for word in ["baseversion", "mainversion", "forkversion"] {
            assert_eq!(data.count(&s, word)?, usize::from(word == expected));
        }
    }
    memory("reopened");
    println!("pinned snapshot + independent fork OK");
    acl(&mut data)
}

fn acl(data: &mut Data) -> Result<()> {
    let index = Index::create_in_ram(data.schema.clone());
    let mut w: IndexWriter = index.writer_with_num_threads(1, 20_000_000)?;
    w.set_merge_policy(Box::new(tantivy::merge_policy::NoMergePolicy));
    for (id, word) in [(1, "alpha"), (2, "beta"), (3, "beta")] {
        data.add(&w, id, 0, word.into())?;
    }
    w.commit()?;
    let reader = index
        .reader_builder()
        .reload_policy(ReloadPolicy::Manual)
        .try_into()?;
    let visible = reader.searcher();
    let q = data.visible(
        BooleanQuery::new_multiterms_query(
            ["alpha", "beta"]
                .map(|v| Term::from_field_text(data.body, v))
                .to_vec(),
        ),
        0,
    );
    let rank = |s: &Searcher, stats: &Searcher| -> Result<Vec<(u64, f32)>> {
        let hits = s.search_with_statistics_provider(
            &q,
            &TopDocs::with_limit(10).order_by_score(),
            stats,
        )?;
        let mut rows = vec![];
        for (score, addr) in hits {
            let id = s
                .segment_reader(addr.segment_ord)
                .fast_fields()
                .u64("id")?
                .first(addr.doc_id)
                .unwrap();
            assert!((1..=3).contains(&id));
            rows.push((id, score));
        }
        assert_eq!(rows.len(), 3);
        Ok(rows)
    };
    let base = rank(&visible, &visible)?;
    assert_eq!(base[0].0, 1);
    for id in 4..104 {
        data.add(&w, id, 1, "alpha".into())?;
    }
    w.commit()?;
    w.merge(&index.searchable_segment_ids()?).wait()?;
    reader.reload()?;
    let mixed = reader.searcher();
    let global = rank(&mixed, &mixed)?;
    assert_ne!(global[0].0, 1);
    let scoped = rank(&mixed, &visible)?;
    assert_eq!(scoped, base);
    println!("acl base={base:?} global={global:?} visible_stats={scoped:?}");
    // The three live documents keep the mixed segment after the deletes.
    for id in 4..104 {
        w.delete_term(Term::from_field_u64(data.id, id));
    }
    w.commit()?;
    reader.reload()?;
    let deleted = reader.searcher();
    assert_eq!(deleted.num_docs(), 3);
    println!("acl deleted={:?}", rank(&deleted, &deleted)?);
    w.merge(&index.searchable_segment_ids()?).wait()?;
    reader.reload()?;
    let merged = reader.searcher();
    println!("acl merged={:?}", rank(&merged, &merged)?);
    assert_eq!(rank(&merged, &merged)?, base);
    Ok(())
}

#[test]
fn scope_statistics() -> Result<()> {
    acl(&mut Data::new())
}
