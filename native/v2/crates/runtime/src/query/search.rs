use super::*;
use meanwhile_compute::GraphView;
use meanwhile_index::SearchHit;
use std::cmp::Reverse;

impl Cursor {
    pub(super) fn lexical(
        &mut self,
        cx: &Context<'_>,
        request: &SearchRequest,
    ) -> Result<Vec<SearchHit>, KernelError> {
        let spec = cx
            .packs
            .search_indexes
            .get(&request.search_index)
            .ok_or_else(|| invalid("unknown search index"))?;
        let result = IndexEngine::text_search_with_analyzers(
            cx.view,
            &request.authorized_scopes,
            &request.search_index,
            &request.query_text,
            &spec.analyzers,
            request.limit,
            &mut self.budget,
        )?;
        self.complete &= result.complete;
        Ok(result.hits)
    }

    pub(super) fn accept_search(
        &mut self,
        cx: &Context<'_>,
        request: SearchRequest,
        chunk: SearchChunk,
    ) -> Result<(), KernelError> {
        // The index and revision were checked before consuming the continuation.
        let (mut hits, lag) = match chunk {
            SearchChunk::Loaded {
                indexed_rev, hits, ..
            } => (hits, indexed_rev < request.snapshot_rev),
            SearchChunk::Unavailable { .. } => (vec![], true),
        };
        let prior = self.text.take();
        let mut scores = BTreeMap::new();
        if prior.is_some() {
            for (entity, score) in self.rows.take().unwrap_or_default() {
                if let Some(Value::Int(score)) = score {
                    scores.insert(entity, score);
                }
            }
        }
        if lag {
            self.complete = false;
            self.degraded = Some("semantic_index_lag".into());
            // An immediately preceding identical read already covered the
            // snapshot, including the delta absent from the external index.
            if !prior.is_some_and(|p| {
                p.search_index == request.search_index
                    && p.query_text == request.query_text
                    && p.limit >= request.limit
            }) {
                for hit in self.lexical(cx, &request)? {
                    merge(&mut scores, hit.entity, hit.score_micros);
                }
            }
        }

        let spec = cx
            .packs
            .search_indexes
            .get(&request.search_index)
            .ok_or_else(|| invalid("unknown search index"))?;
        // Order the partition-authorized candidates before examining the
        // budget. Even a partial prefix must be independent of host order.
        hits.retain(|hit| {
            matches!(&hit.entity, EntityRef::Persistent { scope, .. }
            if request.authorized_scopes.binary_search(scope).is_ok())
        });
        hits.sort_unstable_by(|a, b| {
            b.score_micros
                .cmp(&a.score_micros)
                .then_with(|| a.entity.cmp(&b.entity))
        });
        let mut seen = BTreeSet::new();
        for SearchHit {
            entity,
            score_micros,
        } in hits
        {
            if seen.contains(&entity) {
                continue;
            }
            // Redaction checks liveness and endpoint/tag access. A still-live
            // entity may also have lost its indexed component or content.
            let Some(Value::Map(fields)) =
                cx.view.component(entity.clone(), spec.target_component)?
            else {
                continue;
            };
            if !spec
                .fields
                .iter()
                .any(|field| fields.get(field).is_some_and(|v| *v != Value::Null))
            {
                continue;
            }
            if seen.len() == request.limit as usize
                || self.budget.charge(BudgetKind::Scans, 1).is_err()
            {
                self.complete = false;
                break;
            }
            seen.insert(entity.clone());
            merge(&mut scores, entity, score_micros);
        }
        self.replace(
            rank(scores)
                .into_iter()
                .map(|(entity, score)| (entity, Some(Value::Int(score))))
                .collect(),
        );
        Ok(())
    }
}

// Keep one seed per logical entity. Scores stay in their original fixed-point
// domain, including negative scores and ties, independent of reply order.
fn merge(scores: &mut BTreeMap<EntityRef, i64>, entity: EntityRef, score: i64) {
    scores
        .entry(entity)
        .and_modify(|old| *old = (*old).max(score))
        .or_insert(score);
}

fn rank(scores: BTreeMap<EntityRef, i64>) -> Vec<(EntityRef, i64)> {
    let mut rows: Vec<_> = scores.into_iter().collect();
    rows.sort_unstable_by(|(a, sa), (b, sb)| (Reverse(sa), a).cmp(&(Reverse(sb), b)));
    rows
}
