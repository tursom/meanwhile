use super::*;

impl TransactionPipeline {
    pub(super) fn deliver(
        &mut self,
        cx: &Execution<'_>,
        b: &Bindings,
        mut channel: String,
        bridge: Option<String>,
        mut fields: Fields,
    ) -> ResultOf<()> {
        let mut target = b.scope.clone();
        if let Some(name) = bridge {
            let rule = cx
                .snapshot
                .bridges()
                .iter()
                .find(|s| s.id == name && s.from_scope == b.scope)
                .ok_or_else(denied)?;
            let grant = self
                .req
                .token
                .scope_grants
                .get(&rule.to_scope)
                .ok_or_else(denied)?;
            if !grant.perms.contains(&ActionPerm::Write) {
                return Err(denied());
            }
            target = rule.to_scope.clone();
            channel = rule.channel.clone();
            fields.retain(|key, _| rule.allowed_fields.contains(key));
            // Bridge projections contain data, never handles back into a private graph.
            if fields.values().any(contains_ref) {
                return Err(denied());
            }
        }
        let payload = Value::Map(fields);
        no_overlay(&payload)?;
        self.budget
            .charge(BudgetKind::Bytes, payload.canonical_bytes().len() as u64)?;
        let provenance_occ_id = format!("{}-{}", hex::encode(self.digest.0), b.seq.0);
        let delivery_id = format!("{provenance_occ_id}-{}", self.changes.patches.len());
        let record = DeliveryRecord {
            delivery_id: delivery_id.clone(),
            target_scope: target.clone(),
            channel,
            at_rev: cx.snapshot.revision(),
            at_seq: b.seq,
            payload,
            provenance_occ_id: provenance_occ_id.clone(),
        };
        self.changes.patches.push(PatchOp::PutAudit {
            key: format!("provenance/{provenance_occ_id}"),
            value: Value::Map(Fields::from([
                ("scope".into(), Value::Str(b.scope.0.clone())),
                ("event".into(), Value::List(b.event.clone())),
            ])),
        });
        self.changes.patches.push(PatchOp::AppendInbox {
            scope: target.clone(),
            delivery: record.clone(),
        });
        self.changes.outbox.push(OutboxEntry {
            outbox_seq: 0,
            revision: cx.snapshot.revision(),
            scope: target.clone(),
            kind: "delivery_notify".into(),
            entity: None,
            payload: Value::Str(delivery_id),
        });
        if self.req.token.scope_grants[&target]
            .perms
            .contains(&ActionPerm::Read)
        {
            self.deliveries.push(record)
        }
        Ok(())
    }
}
fn contains_ref(v: &Value) -> bool {
    match v {
        Value::Ref(_) => true,
        Value::List(items) => items.iter().any(contains_ref),
        Value::Map(fields) => fields.values().any(contains_ref),
        _ => false,
    }
}

// The backend assigns the actual global revision (other branches can advance).
// Store only the revision-independent fields in the atomic receipt.
pub(super) fn encode(d: &DeliveryRecord) -> Value {
    Value::List(vec![
        Value::Str(d.delivery_id.clone()),
        Value::Str(d.target_scope.0.clone()),
        Value::Str(d.channel.clone()),
        Value::Int(d.at_seq.0.into()),
        d.payload.clone(),
        Value::Str(d.provenance_occ_id.clone()),
    ])
}
pub(super) fn decode(v: &Value, at_rev: Revision) -> ResultOf<DeliveryRecord> {
    let corrupt = || KernelError::new(ErrorCode::StorageCorrupt, "invalid receipt");
    let Value::List(row) = v else {
        return Err(corrupt());
    };
    let [Value::Str(id), Value::Str(scope), Value::Str(channel), Value::Int(seq), payload, Value::Str(occ)] =
        row.as_slice()
    else {
        return Err(corrupt());
    };
    Ok(DeliveryRecord {
        delivery_id: id.clone(),
        target_scope: ScopeId(scope.clone()),
        channel: channel.clone(),
        at_rev,
        at_seq: Seq(u32::try_from(*seq).map_err(|_| corrupt())?),
        payload: payload.clone(),
        provenance_occ_id: occ.clone(),
    })
}
