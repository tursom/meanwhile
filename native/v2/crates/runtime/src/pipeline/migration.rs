//! Offline rows use the same VM, sort keys and search documents as a normal commit.
use super::*;

pub fn rebuild_index_rows(
    packs: &CompiledPackSet,
    snapshot: &dyn Snapshot,
    entity: &EntityRef,
    components: &BTreeMap<CompTypeId, Value>,
    rows: &mut Vec<OutboxEntry>,
) -> ResultOf<()> {
    if components.is_empty() {
        return Ok(());
    }
    let (scope, _) = persistent(entity)?;
    let token = AuthorityToken {
        principal: "offline".into(),
        purpose: Purpose::Export,
        auth_epoch: 0,
        scope_grants: BTreeMap::from([(
            scope.clone(),
            ScopeGrant {
                perms: [ActionPerm::Read].into(),
                ..Default::default()
            },
        )]),
    };
    let working = WorkingSetOverlay::new();
    let graph = view(snapshot, packs, &token, &working, &[])?;
    TransactionPipeline::index_rows(
        packs,
        &graph,
        &mut BudgetMeter::new(BudgetLimit::default()),
        entity,
        components,
        snapshot.revision(),
        rows,
    )
}

// Only the exact original revision has a valid marker. A successor inherits
// audit data but cannot use it to authorize a retry under the previous lock.
pub(super) fn matches_receipt(
    store: &dyn WorldStore,
    packs: &CompiledPackSet,
    req: &ApplyRequest,
    receipt: &Receipt,
) -> ResultOf<bool> {
    let snapshot = match store.open_snapshot(&req.branch, Some(receipt.revision)) {
        Ok(s) => s,
        Err(e) if e.code == ErrorCode::NotFound => return Ok(false),
        Err(e) => return Err(e),
    };
    let Some(Value::List(marker)) =
        snapshot.read_audit(meanwhile_store::migration::RECEIPT_LOCK)?
    else {
        return Ok(false);
    };
    let [Value::Str(rev), Value::Str(digest), Value::List(layout)] = marker.as_slice() else {
        return Ok(false);
    };
    if *rev != receipt.revision.0.to_string() {
        return Ok(false);
    }
    check_lock(snapshot.as_ref(), packs)?;
    let mut hash = Hash32([0; 32]);
    hex::decode_to_slice(digest, &mut hash.0).map_err(|_| bad())?;
    let mut ids = BTreeMap::new();
    for (old, current) in layout.iter().enumerate() {
        let Value::Int(id) = current else {
            return Err(bad());
        };
        let id = CompTypeId((*id).try_into().map_err(|_| bad())?);
        if ids.insert(id, CompTypeId(old as u32)).is_some() {
            return Err(bad());
        }
    }
    // Re-express numeric IDs in the old layout. Never ignore the authority,
    // redactions, overlays, branch, budget, expected revision or command body.
    let mut original = req.clone();
    let old = |id| {
        ids.get(&id).copied().ok_or_else(|| {
            KernelError::new(ErrorCode::IdempotencyConflict, "unknown component in retry")
        })
    };
    for grant in original.token.scope_grants.values_mut() {
        grant.hidden_comps = std::mem::take(&mut grant.hidden_comps)
            .into_iter()
            .map(old)
            .collect::<ResultOf<_>>()?;
        grant.redacted_fields = std::mem::take(&mut grant.redacted_fields)
            .into_iter()
            .map(|(id, fields)| Ok((old(id)?, fields)))
            .collect::<ResultOf<_>>()?;
    }
    for batch in &mut original.batch.overlays {
        for components in batch
            .nodes
            .iter_mut()
            .map(|n| &mut n.components)
            .chain(batch.edges.iter_mut().map(|e| &mut e.components))
            .chain(
                batch
                    .anchor_edges
                    .iter_mut()
                    .map(|e| &mut e.edge.components),
            )
        {
            *components = std::mem::take(components)
                .into_iter()
                .map(|(id, fields)| Ok((old(id)?, fields)))
                .collect::<ResultOf<_>>()?;
        }
    }
    Ok(changes::request_digest(&original, hash) == receipt.request_digest)
}
