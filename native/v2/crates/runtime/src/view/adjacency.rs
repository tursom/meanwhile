use super::*;

fn matches_mask(bits: CompBitset, filter: &EdgeFilter) -> bool {
    bits.contains_all(filter.required_all)
        && filter.required_any.is_none_or(|any| bits.intersects(any))
}

fn mask(ids: impl Iterator<Item = CompTypeId>) -> CompBitset {
    let mut bits = CompBitset::default();
    for id in ids {
        bits.insert(id);
    }
    bits
}

impl View<'_> {
    pub(super) fn adjacent(
        &self,
        node: &EntityRef,
        dir: Direction,
        filter: &EdgeFilter,
    ) -> Result<Vec<EdgeSummary>, KernelError> {
        let Some((_, grant)) = self.readable_node(node)? else {
            return Ok(vec![]);
        };
        let mut candidates = BTreeMap::new();
        if let EntityRef::Persistent {
            scope,
            id: EntityId::Node(id),
        } = node
        {
            self.scan(scope, id, dir, filter, grant, &mut candidates)?;
        }
        // An anchor's authority can differ from that of its persistent endpoint.
        let overlays = &self.inner.overlays;
        if dir != Direction::Incoming {
            candidates.extend(
                overlays
                    .outgoing
                    .get(node)
                    .into_iter()
                    .flatten()
                    .cloned()
                    .map(|e| (e, None)),
            );
        }
        if dir != Direction::Outgoing {
            candidates.extend(
                overlays
                    .incoming
                    .get(node)
                    .into_iter()
                    .flatten()
                    .cloned()
                    .map(|e| (e, None)),
            );
        }
        let mut summaries = Vec::new();
        for (edge, summary) in candidates {
            if let Some(summary) = summary {
                summaries.push(summary);
                continue;
            }
            let Some((link, g)) = self.readable_edge(&edge)? else {
                continue;
            };
            if !(dir != Direction::Incoming && &link.src == node
                || dir != Direction::Outgoing && &link.dst == node)
            {
                continue;
            }
            let comps = &link.edge.components;
            if filter
                .primary_comp
                .is_some_and(|c| g.hidden_comps.contains(&c) || !comps.contains_key(&c))
            {
                continue;
            }
            let comp_bitset = mask(
                comps
                    .keys()
                    .filter(|c| !g.hidden_comps.contains(c))
                    .copied(),
            );
            if matches_mask(comp_bitset, filter) {
                summaries.push(EdgeSummary {
                    edge,
                    src: link.src.clone(),
                    dst: link.dst.clone(),
                    generation: link.edge.generation,
                    comp_bitset,
                });
            }
        }
        Ok(summaries)
    }

    fn scan(
        &self,
        scope: &ScopeId,
        node: &NodeId,
        dir: Direction,
        filter: &EdgeFilter,
        g: &ScopeGrant,
        candidates: &mut BTreeMap<EntityRef, Option<EdgeSummary>>,
    ) -> Result<(), KernelError> {
        let hidden = mask(g.hidden_comps.iter().copied());
        let visible_bits = |bits: CompBitset| CompBitset {
            lo: bits.lo & !hidden.lo,
            hi: bits.hi & !hidden.hi,
        };
        if filter
            .primary_comp
            .is_some_and(|id| g.hidden_comps.contains(&id))
            || filter.required_all.intersects(hidden)
            || filter
                .required_any
                .is_some_and(|any| visible_bits(any) == CompBitset::default())
        {
            return Ok(());
        }
        let bucket = filter.primary_comp.filter(|id| {
            self.inner
                .packs
                .comp_schemas
                .get(id)
                .is_some_and(|s| s.edge_index)
        });
        // Both loses orientation. Overflow membership and tag values are not
        // encoded in AdjEntry, so keep those on the full authorization path.
        let fast = dir != Direction::Both
            && g.allowed_tags.is_none()
            && !self.inner.overflow_edges
            && filter.primary_comp.is_none_or(|c| c.0 < CompBitset::BITS);
        let mut page = 0;
        loop {
            let (entries, more) = self
                .inner
                .snapshot
                .scan_adj(scope, node, dir, bucket, page)?;
            for entry in entries {
                let id = EntityRef::Persistent {
                    scope: scope.clone(),
                    id: EntityId::Edge(entry.edge_id),
                };
                let bits = visible_bits(entry.comp_bitset);
                if self.inner.working.contains_key(&id) {
                    candidates.insert(id, None);
                } else if matches_mask(bits, filter) {
                    if !fast || bits == CompBitset::default() {
                        candidates.insert(id, None);
                        continue;
                    }
                    let peer = persistent_node(scope, &entry.peer);
                    if filter.primary_comp.is_some_and(|c| !bits.contains(c))
                        || self.readable_node(&peer)?.is_none()
                    {
                        continue;
                    }
                    let start = persistent_node(scope, node);
                    let (src, dst) = if dir == Direction::Outgoing {
                        (start, peer)
                    } else {
                        (peer, start)
                    };
                    candidates.insert(
                        id.clone(),
                        Some(EdgeSummary {
                            edge: id,
                            src,
                            dst,
                            generation: entry.generation,
                            comp_bitset: bits,
                        }),
                    );
                }
            }
            if !more {
                break;
            }
            page = page.checked_add(1).ok_or_else(|| {
                KernelError::new(ErrorCode::StorageCorrupt, "adjacency page overflow")
            })?;
        }
        // A newly installed component may introduce a bucket membership not
        // yet present in the snapshot. Direction and endpoints are rechecked.
        for (id, changes) in self.inner.working {
            if matches!(id, EntityRef::Persistent { scope: s, id: EntityId::Edge(_) } if s == scope)
                && changes.keys().any(|c| {
                    bucket.is_none_or(|b| b == *c)
                        && self
                            .inner
                            .packs
                            .comp_schemas
                            .get(c)
                            .is_some_and(|s| s.edge_index)
                })
            {
                candidates.insert(id.clone(), None);
            }
        }
        Ok(())
    }
}
