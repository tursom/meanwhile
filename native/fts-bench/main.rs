mod corpus;
mod lifecycle;
mod tokenizer;

use jieba_rs::Jieba;
use std::time::Instant;
use tantivy::collector::TopDocs;
use tantivy::query::BooleanQuery;
use tantivy::schema::{Schema, FAST, TEXT};
use tantivy::tokenizer::PreTokenizedString;
use tantivy::{doc, Index, IndexWriter, Term};
use tokenizer::Mode;

fn run(
    mode: Mode,
    jieba: &Jieba,
    docs: &[String],
    queries: &[(&str, usize)],
) -> tantivy::Result<()> {
    let dir = tempfile::tempdir()?;
    let mut schema = Schema::builder();
    let id = schema.add_u64_field("id", FAST);
    let body = schema.add_text_field("body", TEXT);
    let index = Index::create_in_dir(dir.path(), schema.build())?;
    let mut default = index.tokenizers().get("default").unwrap();
    let mut tokenize = |s: &str| mode.tokens(s, jieba, &mut default);
    let start = Instant::now();
    let mut writer: IndexWriter = index.writer_with_num_threads(1, 128_000_000)?;
    for (i, text) in docs.iter().enumerate() {
        let pre = PreTokenizedString {
            text: text.clone(),
            tokens: tokenize(text),
        };
        writer.add_document(doc!(id => i as u64, body => pre))?;
    }
    writer.commit()?;
    writer.wait_merging_threads()?;
    let build = start.elapsed().as_secs_f64();
    let searcher = index.reader()?.searcher();
    assert_eq!(searcher.num_docs(), docs.len() as u64);
    let mib = searcher.space_usage()?.total().get_bytes() as f64 / 1048576.;
    let ids = searcher
        .segment_readers()
        .iter()
        .map(|s| s.fast_fields().u64("id"))
        .collect::<tantivy::Result<Vec<_>>>()?;
    let mut times = vec![];
    let mut ranks = vec![];
    for round in 0..=20 {
        for &(q, target) in queries {
            let start = Instant::now();
            let mut terms: Vec<_> = tokenize(q)
                .into_iter()
                .map(|t| Term::from_field_text(body, &t.text))
                .collect();
            terms.sort_unstable();
            terms.dedup();
            let query = BooleanQuery::new_multiterms_query(terms);
            let hits = searcher.search(&query, &TopDocs::with_limit(10).order_by_score())?;
            let found: Vec<_> = hits
                .iter()
                .map(|(_, addr)| {
                    ids[addr.segment_ord as usize].first(addr.doc_id).unwrap() as usize
                })
                .collect();
            let us = start.elapsed().as_secs_f64() * 1e6;
            if round == 0 {
                let rank = found.iter().position(|&x| x == target).map_or(0, |r| r + 1);
                ranks.push(rank);
                if rank != 1 {
                    eprintln!(
                        "{mode:?} {q}: rank={rank}, first={}",
                        found.first().map_or("-", |&i| docs[i].as_str())
                    );
                }
            } else {
                times.push(us);
            }
        }
    }
    times.sort_unstable_by(f64::total_cmp);
    let p = |n| times[times.len() * n / 100 - 1];
    let top = |k| ranks.iter().filter(|&&r| r > 0 && r <= k).count();
    let mrr = ranks
        .iter()
        .filter(|&&r| r > 0)
        .map(|&r| 1. / r as f64)
        .sum::<f64>()
        / ranks.len() as f64;
    println!(
        "{mode:?}\t{build:.3}\t{mib:.2}\t{:.1}\t{:.1}\t{}\t{}\t{mrr:.3}",
        p(50),
        p(95),
        top(1),
        top(10)
    );
    Ok(())
}

fn main() -> Result<(), Box<dyn std::error::Error>> {
    if std::env::args().nth(1).as_deref() == Some("lifecycle") {
        let n = std::env::args()
            .nth(2)
            .unwrap_or_else(|| "100000".into())
            .parse()?;
        lifecycle::run(n)?;
        return Ok(());
    }
    let n = std::env::args()
        .nth(1)
        .unwrap_or_else(|| "10000".into())
        .parse()?;
    let (docs, queries) = corpus::build(n);
    let start = Instant::now();
    let jieba = Jieba::new();
    println!(
        "docs={n} queries={} jieba_init_ms={}",
        queries.len(),
        start.elapsed().as_millis()
    );
    println!("mode\tbuild_s\tMiB\tp50_us\tp95_us\ttop1\ttop10\tmrr10");
    for mode in Mode::ALL {
        run(mode, &jieba, &docs, &queries)?;
    }
    Ok(())
}
