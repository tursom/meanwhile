use crate::analyze::{tokens, ALL};
use crate::{in_scope, scan, IndexEngine, IndexPageReader, SearchHit, SearchResult};
use meanwhile_blueprint::AnalyzerKind;
use meanwhile_model::{BudgetKind, BudgetMeter, ErrorCode, KernelError, ScopeId};
use std::collections::{BTreeMap, BTreeSet};
use tantivy::collector::TopDocs;
use tantivy::directory::RamDirectory;
use tantivy::query::{BooleanQuery, BoostQuery, Query, TermQuery};
use tantivy::schema::{IndexRecordOption, Schema, TextFieldIndexing, TextOptions};
use tantivy::tokenizer::PreTokenizedString;
use tantivy::{doc, Index, SegmentReader, TantivyDocument, Term};

fn failure(_: tantivy::TantivyError) -> KernelError {
    KernelError::new(ErrorCode::InternalError, "Tantivy search failed")
}

fn empty(truncated_by: Option<BudgetKind>) -> SearchResult {
    SearchResult {
        hits: vec![],
        complete: truncated_by.is_none(),
        truncated_by,
    }
}

impl IndexEngine {
    pub fn text_search(
        reader: &dyn IndexPageReader,
        authorized_scopes: &[ScopeId],
        search_name: &str,
        query: &str,
        limit: u32,
        budget: &mut BudgetMeter,
    ) -> Result<SearchResult, KernelError> {
        Self::text_search_with_analyzers(
            reader,
            authorized_scopes,
            search_name,
            query,
            ALL,
            limit,
            budget,
        )
    }

    /// Build a single immutable segment from this redacted snapshot only.
    /// Filtering a shared index at query time would leak hidden BM25 statistics.
    pub fn text_search_with_analyzers(
        reader: &dyn IndexPageReader,
        authorized_scopes: &[ScopeId],
        search_name: &str,
        query: &str,
        analyzers: &[AnalyzerKind],
        limit: u32,
        budget: &mut BudgetMeter,
    ) -> Result<SearchResult, KernelError> {
        if authorized_scopes.is_empty() || query.is_empty() {
            return Ok(empty(None));
        }
        if budget
            .charge(BudgetKind::Bytes, query.len() as u64)
            .is_err()
        {
            return Ok(empty(Some(BudgetKind::Bytes)));
        }
        let terms: BTreeSet<_> = tokens(query, analyzers)
            .into_iter()
            .map(|t| t.text)
            .collect();
        if terms.is_empty() {
            return Ok(empty(None));
        }
        let mut docs = BTreeMap::new();
        for scope in authorized_scopes.iter().collect::<BTreeSet<_>>() {
            for (entity, text) in reader.read_search_documents(scope, search_name)? {
                if !in_scope(&entity, scope) {
                    continue;
                }
                if !scan(budget)? {
                    return Ok(empty(Some(BudgetKind::Scans)));
                }
                if budget.charge(BudgetKind::Bytes, text.len() as u64).is_err() {
                    return Ok(empty(Some(BudgetKind::Bytes)));
                }
                if docs.insert(entity, text).is_some() {
                    return Err(KernelError::new(
                        ErrorCode::StorageCorrupt,
                        "duplicate search document",
                    ));
                }
            }
        }
        if docs.is_empty() {
            return Ok(empty(None));
        }
        let mut schema = Schema::builder();
        let options = TextFieldIndexing::default().set_index_option(IndexRecordOption::WithFreqs);
        let field =
            schema.add_text_field("body", TextOptions::default().set_indexing_options(options));
        let mut writer = Index::builder()
            .schema(schema.build())
            .single_segment_index_writer::<TantivyDocument>(RamDirectory::create(), 16_000_000)
            .map_err(failure)?;
        // With one unsorted segment and no deletions, DocId is the insertion
        // ordinal, so a lower DocId also means a smaller EntityRef.
        let mut entities = Vec::with_capacity(docs.len());
        for (entity, text) in docs {
            let tokens = tokens(&text, analyzers);
            if tokens.is_empty() {
                continue;
            }
            writer
                .add_document(doc!(field => PreTokenizedString { text, tokens }))
                .map_err(failure)?;
            entities.push(entity);
        }
        if entities.is_empty() {
            return Ok(empty(None));
        }
        let index = writer.finalize().map_err(failure)?;
        let searcher = index.reader().map_err(failure)?.searcher();
        let clauses = terms
            .into_iter()
            .map(|text| -> Box<dyn Query> {
                let weight = match text.as_bytes()[0] {
                    b't' => 0.125,
                    b'c' => 0.25,
                    b'b' => 0.5,
                    _ => 1.0,
                };
                let term = Term::from_field_text(field, &text);
                Box::new(BoostQuery::new(
                    Box::new(TermQuery::new(term, IndexRecordOption::WithFreqs)),
                    weight,
                ))
            })
            .collect();
        let limit = limit as usize;
        let top = TopDocs::with_limit(entities.len().min(limit.saturating_add(1))).tweak_score(
            |_: &SegmentReader| |_: u32, score: f32| (f64::from(score) * 1_000_000.).round() as i64,
        );
        let ranked = searcher
            .search(&BooleanQuery::union(clauses), &top)
            .map_err(failure)?;
        let complete = ranked.len() <= limit;
        let hits = ranked
            .into_iter()
            .take(limit)
            .map(|(score_micros, addr)| SearchHit {
                entity: entities[addr.doc_id as usize].clone(),
                score_micros,
            })
            .collect();
        Ok(SearchResult {
            hits,
            complete,
            truncated_by: None,
        })
    }
}
