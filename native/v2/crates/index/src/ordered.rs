use crate::{in_scope, scan, Bound, IndexEngine, IndexHit, IndexPageReader, IndexScanResult};
use meanwhile_model::{BudgetKind, BudgetMeter, ErrorCode, KernelError, ScopeId, Value};
use std::cmp::Reverse;
use std::collections::{BTreeSet, BinaryHeap};

fn key(hit: &IndexHit) -> (&[Value], &meanwhile_model::EntityRef) {
    (&hit.sort_key, &hit.entity)
}

// Bounds apply only to the column immediately after the equality prefix.
// A full-key lookup with both bounds unbounded is valid too.
fn seek(
    mut rows: Vec<IndexHit>,
    prefix: &[Value],
    lo: &Bound,
    hi: &Bound,
) -> impl ExactSizeIterator<Item = IndexHit> {
    if !rows.is_sorted_by(|a, b| key(a) <= key(b)) {
        rows.sort_unstable_by(|a, b| key(a).cmp(&key(b)));
    }
    let start = rows.partition_point(|h| h.sort_key.as_slice() < prefix);
    let end = start + rows[start..].partition_point(|h| h.sort_key.starts_with(prefix));
    if matches!((lo, hi), (Bound::Unbounded, Bound::Unbounded)) {
        rows.truncate(end);
        return rows.into_iter().skip(start);
    }
    let column = prefix.len();
    let start = start
        + rows[start..end].partition_point(|h| match (h.sort_key.get(column), lo) {
            (None, _) => true,
            (_, Bound::Unbounded) => false,
            (Some(v), Bound::Included(x)) => v < x,
            (Some(v), Bound::Excluded(x)) => v <= x,
        });
    let end = start
        + rows[start..end].partition_point(|h| match hi {
            Bound::Unbounded => true,
            Bound::Included(x) => &h.sort_key[column] <= x,
            Bound::Excluded(x) => &h.sort_key[column] < x,
        });
    rows.truncate(end);
    rows.into_iter().skip(start)
}

impl IndexEngine {
    /// A partial minimum is unsafe for callers using it as a breakpoint.
    pub fn index_min(
        reader: &dyn IndexPageReader,
        scopes: &[ScopeId],
        index_name: &str,
        prefix: &[Value],
        lo: Bound,
        hi: Bound,
        budget: &mut BudgetMeter,
    ) -> Result<Option<IndexHit>, KernelError> {
        let page = Self::index_range(reader, scopes, index_name, prefix, lo, hi, 1, budget)?;
        if page.truncated_by.is_some() {
            return Err(KernelError::new(
                ErrorCode::BudgetExceeded,
                "incomplete index minimum",
            ));
        }
        Ok(page.hits.into_iter().next())
    }

    /// Merge sorted partitions, charging one scan per in-range entry brought
    /// into the heap. Never emit an unverified head on budget exhaustion.
    #[allow(clippy::too_many_arguments)]
    pub fn index_range(
        reader: &dyn IndexPageReader,
        scopes: &[ScopeId],
        index_name: &str,
        prefix: &[Value],
        lo: Bound,
        hi: Bound,
        limit: u32,
        budget: &mut BudgetMeter,
    ) -> Result<IndexScanResult, KernelError> {
        let mut page = IndexScanResult {
            hits: vec![],
            complete: false,
            truncated_by: None,
        };
        let mut streams = Vec::new();
        let mut heads = BinaryHeap::new();
        for scope in scopes.iter().collect::<BTreeSet<_>>() {
            let mut rows = reader.read_ordered_entries(scope, index_name, prefix)?;
            rows.retain(|h| in_scope(&h.entity, scope));
            let mut stream = seek(rows, prefix, &lo, &hi);
            if let Some(hit) = stream.next() {
                if limit == 0 {
                    return Ok(page);
                }
                if !scan(budget)? {
                    page.truncated_by = Some(BudgetKind::Scans);
                    return Ok(page);
                }
                heads.push(Reverse((hit.sort_key, hit.entity, streams.len())));
                streams.push(stream);
            }
        }
        while let Some(Reverse((sort_key, entity, source))) = heads.pop() {
            page.hits.push(IndexHit { sort_key, entity });
            let stream = &mut streams[source];
            if page.hits.len() == limit as usize {
                page.complete = heads.is_empty() && stream.len() == 0;
                return Ok(page);
            }
            if let Some(hit) = stream.next() {
                if !scan(budget)? {
                    page.truncated_by = Some(BudgetKind::Scans);
                    return Ok(page);
                }
                heads.push(Reverse((hit.sort_key, hit.entity, source)));
            }
        }
        page.complete = true;
        Ok(page)
    }
}
