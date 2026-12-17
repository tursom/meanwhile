use super::*;
use meanwhile_blueprint::TargetKind;
use meanwhile_model::OverlayId;

#[derive(Default)]
pub(super) struct OverlaySet<'a> {
    pub(super) scopes: BTreeMap<OverlayId, &'a ScopeId>,
    pub(super) nodes: BTreeMap<EntityRef, &'a Node>,
    pub(super) edges: BTreeMap<EntityRef, Arc<LinkedEdge<'a>>>,
    pub(super) outgoing: BTreeMap<EntityRef, Vec<EntityRef>>,
    pub(super) incoming: BTreeMap<EntityRef, Vec<EntityRef>>,
}

fn invalid(message: &str) -> KernelError {
    KernelError::new(ErrorCode::SchemaInvalid, message)
}

fn local(overlay: OverlayId, id: &NodeId) -> EntityRef {
    EntityRef::Ephemeral {
        overlay,
        id: EntityId::Node(id.clone()),
    }
}

impl<'a> OverlaySet<'a> {
    pub(super) fn mount(
        packs: &CompiledPackSet,
        token: &AuthorityToken,
        batches: &'a [EphemeralBatch],
    ) -> Result<Self, KernelError> {
        let mut set = Self::default();
        for batch in batches {
            if grant(token, &batch.authority_scope).is_none() {
                continue;
            }
            let overlay = batch.overlay_id;
            if set.scopes.insert(overlay, &batch.authority_scope).is_some() {
                return Err(invalid("duplicate overlay id"));
            }
            for node in &batch.nodes {
                validate(packs, TargetKind::Node, &node.components)?;
                if set.nodes.insert(local(overlay, &node.id), node).is_some() {
                    return Err(invalid("duplicate overlay node"));
                }
            }
            for edge in &batch.edges {
                set.insert(
                    packs,
                    overlay,
                    edge,
                    local(overlay, &edge.src),
                    local(overlay, &edge.dst),
                )?;
            }
            for anchor in &batch.anchor_edges {
                if !matches!(
                    (&anchor.src_ref, &anchor.dst_ref),
                    (EntityRef::Persistent { .. }, EntityRef::Ephemeral { .. })
                        | (EntityRef::Ephemeral { .. }, EntityRef::Persistent { .. })
                ) {
                    return Err(invalid(
                        "anchor must connect an overlay node to a persistent node",
                    ));
                }
                set.insert(
                    packs,
                    overlay,
                    &anchor.edge,
                    anchor.src_ref.clone(),
                    anchor.dst_ref.clone(),
                )?;
            }
        }
        Ok(set)
    }

    fn insert(
        &mut self,
        packs: &CompiledPackSet,
        overlay: OverlayId,
        edge: &'a Edge,
        src: EntityRef,
        dst: EntityRef,
    ) -> Result<(), KernelError> {
        validate(packs, TargetKind::Edge, &edge.components)?;
        for (endpoint, id) in [(&src, &edge.src), (&dst, &edge.dst)] {
            if !matches!(entity_id(endpoint), EntityId::Node(node) if node == id) {
                return Err(invalid("inconsistent overlay endpoint"));
            }
            // Do not resolve persistent anchors at mount time. Missing and
            // inaccessible endpoints both produce an invisible edge on read.
            if let EntityRef::Ephemeral { overlay: owner, .. } = endpoint {
                if *owner != overlay || !self.nodes.contains_key(endpoint) {
                    return Err(invalid("missing local overlay endpoint"));
                }
            }
        }
        let key = EntityRef::Ephemeral {
            overlay,
            id: EntityId::Edge(edge.id.clone()),
        };
        self.outgoing
            .entry(src.clone())
            .or_default()
            .push(key.clone());
        self.incoming
            .entry(dst.clone())
            .or_default()
            .push(key.clone());
        if self
            .edges
            .insert(
                key,
                Arc::new(LinkedEdge {
                    edge: Shared::Overlay(edge),
                    src,
                    dst,
                }),
            )
            .is_some()
        {
            return Err(invalid("duplicate overlay edge"));
        }
        Ok(())
    }
}

fn validate(
    packs: &CompiledPackSet,
    target: TargetKind,
    components: &Components,
) -> Result<(), KernelError> {
    if target == TargetKind::Edge && components.is_empty() {
        return Err(invalid("empty overlay edge"));
    }
    for (id, value) in components {
        let Some(schema) = packs.comp_schemas.get(id) else {
            return Err(invalid("unknown overlay component"));
        };
        if !schema.ephemeral
            || !(schema.target == TargetKind::Any || schema.target == target)
            || !schema
                .requires
                .iter()
                .all(|dep| components.contains_key(dep))
        {
            return Err(invalid(
                "invalid overlay component placement or prerequisites",
            ));
        }
        let Value::Map(fields) = value else {
            return Err(invalid("expected component fields"));
        };
        // Batches carry materialized components, including optional/defaulted fields.
        if fields.len() != schema.fields.len()
            || !schema.fields.iter().all(|(key, field)| {
                fields
                    .get(key)
                    .is_some_and(|v| matches_type(&field.ty, v) && field.in_bounds(v))
            })
        {
            return Err(invalid("invalid overlay component fields"));
        }
    }
    Ok(())
}

fn matches_type(ty: &str, value: &Value) -> bool {
    let inner = |prefix| ty.strip_prefix(prefix)?.strip_suffix(')');
    if let Some(ty) = inner("optional(") {
        return value == &Value::Null || matches_type(ty, value);
    }
    if let Some(ty) = inner("list(") {
        return matches!(value, Value::List(items) if items.iter().all(|item| matches_type(ty, item)));
    }
    match (ty, value) {
        ("int", Value::Int(_))
        | ("bool", Value::Bool(_))
        | ("str", Value::Str(_))
        | ("decimal", Value::Decimal(_))
        | ("rational", Value::Rational(_))
        | ("ref" | "ref(any)", Value::Ref(_)) => true,
        ("ref(node)", Value::Ref(id)) => matches!(entity_id(id), EntityId::Node(_)),
        ("ref(edge)", Value::Ref(id)) => matches!(entity_id(id), EntityId::Edge(_)),
        _ => false,
    }
}
