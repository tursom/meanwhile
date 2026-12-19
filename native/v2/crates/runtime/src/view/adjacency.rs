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
        self.try_adjacent(node, dir, filter, |_| Ok(()))
            .map(|summaries| summaries.into_values().collect())
    }

    /// Let a caller stop during paging on a decisive result as well as on an
    /// error. Both paths see exactly the same authorized, deduplicated edges.
    pub(crate) fn try_adjacent<E: From<KernelError>>(
        &self,
        node: &EntityRef,
        dir: Direction,
        filter: &EdgeFilter,
        mut accept: impl FnMut(&EdgeSummary) -> Result<(), E>,
    ) -> Result<BTreeMap<EntityRef, EdgeSummary>, E> {
        let Some((_, grant)) = self.readable_node(node)? else {
            return Ok(BTreeMap::new());
        };
        let mut summaries = BTreeMap::new();
        let mut add = |edge: EntityRef, cached: Option<EdgeSummary>| -> Result<(), E> {
            if summaries.contains_key(&edge) {
                return Ok(());
            }
            let summary = if let Some(summary) = cached {
                summary
            } else {
                let Some((link, g)) = self.readable_edge(&edge)? else {
                    return Ok(());
                };
                if !(dir != Direction::Incoming && &link.src == node
                    || dir != Direction::Outgoing && &link.dst == node)
                {
                    return Ok(());
                }
                let comps = &link.edge.components;
                if filter
                    .primary_comp
                    .is_some_and(|c| g.hidden_comps.contains(&c) || !comps.contains_key(&c))
                {
                    return Ok(());
                }
                let comp_bitset = mask(
                    comps
                        .keys()
                        .filter(|c| !g.hidden_comps.contains(c))
                        .copied(),
                );
                if !matches_mask(comp_bitset, filter) {
                    return Ok(());
                }
                EdgeSummary {
                    edge: edge.clone(),
                    src: link.src.clone(),
                    dst: link.dst.clone(),
                    generation: link.edge.generation,
                    comp_bitset,
                }
            };
            accept(&summary)?;
            summaries.insert(edge, summary);
            Ok(())
        };
        if let EntityRef::Persistent {
            scope,
            id: EntityId::Node(id),
        } = node
        {
            self.scan(scope, id, dir, filter, grant, &mut add)?;
            if let Some(edges) = self.inner.working.incident.get(node) {
                for edge in edges {
                    add(edge.clone(), None)?;
                }
            }
        }
        // An anchor's authority can differ from that of its persistent endpoint.
        let overlays = &self.inner.overlays;
        for (excluded, index) in [
            (Direction::Incoming, &overlays.outgoing),
            (Direction::Outgoing, &overlays.incoming),
        ] {
            if dir != excluded {
                for edge in index.get(node).into_iter().flatten() {
                    add(edge.clone(), None)?;
                }
            }
        }
        Ok(summaries)
    }

    fn scan<E: From<KernelError>>(
        &self,
        scope: &ScopeId,
        node: &NodeId,
        dir: Direction,
        filter: &EdgeFilter,
        g: &ScopeGrant,
        add: &mut impl FnMut(EntityRef, Option<EdgeSummary>) -> Result<(), E>,
    ) -> Result<(), E> {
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
                if self.inner.working.deleted.contains(&id) {
                    continue;
                }
                if self.inner.working.components.contains_key(&id) {
                    add(id, None)?;
                } else if matches_mask(bits, filter) {
                    if !fast || bits == CompBitset::default() {
                        add(id, None)?;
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
                    add(
                        id.clone(),
                        Some(EdgeSummary {
                            edge: id,
                            src,
                            dst,
                            generation: entry.generation,
                            comp_bitset: bits,
                        }),
                    )?;
                }
            }
            if !more {
                break;
            }
            page = page.checked_add(1).ok_or_else(|| {
                KernelError::new(ErrorCode::StorageCorrupt, "adjacency page overflow")
            })?;
        }
        Ok(())
    }
}
