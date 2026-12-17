use crate::analyze::{postings_with_analyzers, ALL, LENGTH};
use crate::{in_scope, scan, IndexEngine, IndexPageReader, SearchHit, SearchResult};
use meanwhile_blueprint::AnalyzerKind;
use meanwhile_model::{BudgetKind, BudgetMeter, EntityRef, ErrorCode, KernelError, ScopeId};
use std::collections::{BTreeMap, BTreeSet};

const LENGTH_SCALE: u128 = 1_000_000_000;
const LOG_SCALE: u128 = 1_000_000_000_000_000;

// ln(1 + (N - df + 1/2) / (df + 1/2)). Reduce x to
// [1, 2), then ln(x) = 2 * atanh((x-1)/(x+1)). Here z <= 1/3, so the
// omitted tail after z^31 contributes less than one LOG_SCALE unit.
fn idf(n: u128, df: u128) -> u128 {
    let num = 2 * (n + 1);
    let den = 2 * df + 1;
    let shift = (num / den).ilog2();
    let den = den << shift;
    let z = (num - den) * LOG_SCALE / (num + den);
    let square = z * z / LOG_SCALE;
    let mut power = z;
    let mut log = u128::from(shift) * 693_147_180_559_945;
    for odd in (1..=31).step_by(2) {
        log += 2 * power / odd;
        power = power * square / LOG_SCALE;
    }
    log
}

#[derive(Default)]
struct Corpus {
    lengths: BTreeMap<EntityRef, u32>,
    total: u128,
}

impl Corpus {
    fn score(
        &self,
        term: &str,
        rows: BTreeMap<EntityRef, u32>,
        scores: &mut BTreeMap<EntityRef, i64>,
    ) -> Result<(), KernelError> {
        let n = self.lengths.len() as u128;
        let df = rows.len() as u128;
        let corrupt = || KernelError::new(ErrorCode::StorageCorrupt, "missing document length");
        if df > n {
            return Err(corrupt());
        }
        let weight = idf(n, df);
        // Exact words and adjacent CJK pairs carry the most evidence.
        let divisor = if term.starts_with("t:") {
            8
        } else if term.starts_with("c:") {
            4
        } else {
            1
        };
        for (entity, freq) in rows {
            let length = self.lengths.get(&entity).ok_or_else(corrupt)?;
            let relative = u128::from(*length) * n * LENGTH_SCALE / self.total;
            // BM25 with k1 = 6/5, b = 3/4. Scale out the fractions and round
            // to micros once per weighted term. All products fit in u128 for
            // u32 lengths/frequencies and a corpus of up to u64::MAX rows.
            let tf = u128::from(freq);
            let numerator = weight * 22 * tf * LENGTH_SCALE;
            let denominator =
                ((10 * tf + 3) * LENGTH_SCALE + 9 * relative) * (LOG_SCALE / 1_000_000) * divisor;
            let micros = ((numerator + denominator / 2) / denominator) as i64;
            let score = scores.entry(entity).or_default();
            *score = score.saturating_add(micros);
        }
        Ok(())
    }
}

struct Query<'a> {
    reader: &'a dyn IndexPageReader,
    scopes: BTreeSet<&'a ScopeId>,
    name: &'a str,
}

impl Query<'_> {
    fn read(
        &self,
        term: &str,
        budget: &mut BudgetMeter,
    ) -> Result<(BTreeMap<EntityRef, u32>, bool), KernelError> {
        let mut rows = BTreeMap::new();
        for scope in &self.scopes {
            for (entity, freq) in self.reader.read_search_postings(scope, self.name, term)? {
                if !in_scope(&entity, scope) {
                    continue;
                }
                if !scan(budget)? {
                    return Ok((rows, false));
                }
                if freq == 0 || rows.insert(entity, freq).is_some() {
                    return Err(KernelError::new(
                        ErrorCode::StorageCorrupt,
                        "invalid search posting",
                    ));
                }
            }
        }
        Ok((rows, true))
    }
}

impl IndexEngine {
    /// Score distinct query terms against the union of visible partitions.
    /// Every visible posting (including a length row) costs one scan. Load
    /// lengths only on the first match and never normalize with partial stats.
    /// A budget-truncated ranking includes only fully scanned terms. Missing
    /// length records for matching documents are reported as `StorageCorrupt`.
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

    /// Search an index built with the specified subset of analyzers.
    pub fn text_search_with_analyzers(
        reader: &dyn IndexPageReader,
        authorized_scopes: &[ScopeId],
        search_name: &str,
        query: &str,
        analyzers: &[AnalyzerKind],
        limit: u32,
        budget: &mut BudgetMeter,
    ) -> Result<SearchResult, KernelError> {
        if authorized_scopes.is_empty() {
            return Ok(SearchResult {
                hits: Vec::new(),
                complete: true,
                truncated_by: None,
            });
        }
        let source = Query {
            reader,
            scopes: authorized_scopes.iter().collect(),
            name: search_name,
        };
        let mut corpus = Corpus::default();
        let mut scores = BTreeMap::new();
        let mut truncated_by = None;
        let mut terms = postings_with_analyzers(query, analyzers);
        terms.remove(LENGTH);
        // Process whole words and pairs ahead of fuzzy evidence on a tight budget.
        let mut terms: Vec<_> = terms.into_keys().collect();
        terms.sort_by_key(|term| term.starts_with("t:") || term.starts_with("c:"));
        for term in terms {
            let (rows, complete) = source.read(&term, budget)?;
            if !complete {
                truncated_by = Some(BudgetKind::Scans);
                break;
            }
            if rows.is_empty() {
                continue;
            }
            if corpus.lengths.is_empty() {
                let (lengths, complete) = source.read(LENGTH, budget)?;
                if !complete {
                    truncated_by = Some(BudgetKind::Scans);
                    break;
                }
                corpus.total = lengths.values().map(|&n| u128::from(n)).sum();
                corpus.lengths = lengths;
            }
            corpus.score(&term, rows, &mut scores)?;
        }
        let mut hits: Vec<_> = scores
            .into_iter()
            .map(|(entity, score_micros)| SearchHit {
                entity,
                score_micros,
            })
            .collect();
        let order = |a: &SearchHit, b: &SearchHit| {
            b.score_micros
                .cmp(&a.score_micros)
                .then_with(|| a.entity.cmp(&b.entity))
        };
        let limited = hits.len() > limit as usize;
        if limited {
            hits.select_nth_unstable_by(limit as usize, order);
            hits.truncate(limit as usize);
        }
        hits.sort_unstable_by(order);
        Ok(SearchResult {
            hits,
            complete: !limited && truncated_by.is_none(),
            truncated_by,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::idf;

    #[test]
    fn fixed_log_matches_reference_across_range_reductions() {
        // Reference ln((2N+2)/3) scaled by 10^15. Allow truncation of the
        // series terms and one rounding error per power of two removed.
        for (n, expected) in [
            (1, 287_682_072_451_780),
            (2, 693_147_180_559_945),
            (4, 1_203_972_804_325_935),
            (1_000_000_000, 20_317_800_729_838_246),
            (u128::from(u64::MAX), 43_955_954_447_728_335),
        ] {
            assert!(idf(n, 1).abs_diff(expected) < 100, "N={n}");
        }
    }

    #[test]
    fn rarer_terms_have_higher_weight() {
        for df in 1..4096 {
            assert!(idf(4096, df) > idf(4096, df + 1));
        }
    }
}
