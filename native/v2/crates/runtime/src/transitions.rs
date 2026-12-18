//! Intermediate versions exist only in this overlay. No revision is reserved
//! until the caller has validated every stage and the final result digest.
use crate::evolution::{self, Options, Prepared};
use meanwhile_blueprint::{BlueprintDoc, CompiledPackSet};
use meanwhile_model::*;
use meanwhile_store::{AdjEntry, BridgeSpec, DeliveryRecord, EntityVisitor, PatchOp, Snapshot};
use sha2::{Digest, Sha256};
use std::collections::BTreeMap;
use std::sync::Arc;

type ResultOf<T> = Result<T, KernelError>;
type Components = BTreeMap<CompTypeId, Value>;

pub fn result_digest(data: &[u8]) -> Hash32 {
    let mut hash = Sha256::new();
    hash.update(b"meanwhile/blueprint-result/v1\0");
    hash.update(data);
    Hash32(hash.finalize().into())
}

pub struct Stage {
    pub docs: Vec<BlueprintDoc>,
    pub packs: Arc<CompiledPackSet>,
}

pub fn prepare(
    snapshot: &dyn Snapshot,
    initial: &CompiledPackSet,
    stages: &[Stage],
    token: &AuthorityToken,
    mut options: Options,
    stage_ids: &[BTreeMap<String, String>],
) -> ResultOf<Prepared> {
    if stages.is_empty() || stages.len() > 16 {
        return Err(KernelError::new(
            ErrorCode::BudgetExceeded,
            "invalid blueprint stage count",
        ));
    }
    if stage_ids.len() + 1 != stages.len() {
        return Err(unsupported());
    }
    if stages.len() == 1 {
        return evolution::prepare(
            snapshot,
            initial,
            &stages[0].packs,
            &stages[0].docs,
            token,
            &options,
        );
    }
    let mut before = initial;
    let mut overlay = Overlay {
        base: snapshot,
        edits: BTreeMap::new(),
    };
    let mut result = Prepared::default();
    let limit = BudgetLimit::default();
    let mut size = 0usize;
    for (index, stage) in stages.iter().enumerate() {
        if index > 0 {
            options.source_doc_ids.clone_from(&stage_ids[index - 1]);
        }
        // Supply only the parameters claimed by this step. The final step
        // rejects any leftovers and runs optional installations exactly once.
        let mut step = Options {
            source_doc_ids: options.source_doc_ids.clone(),
            ..Default::default()
        };
        if index + 1 == stages.len() {
            step = std::mem::take(&mut options);
        } else {
            for doc in &stage.docs {
                let id = &doc.pack.id;
                let Some((_, from)) = before.pack_order.iter().find(|(key, _)| key == id) else {
                    continue;
                };
                if *from == doc.pack.version {
                    continue;
                }
                if let Some(params) = options.migration_params.get_mut(id) {
                    for m in &doc.migrations {
                        if m.from == *from && m.to == doc.pack.version {
                            if let Some(args) = params.remove(&m.id) {
                                step.migration_params
                                    .entry(id.clone())
                                    .or_default()
                                    .insert(m.id.clone(), args);
                            }
                        }
                    }
                    if params.is_empty() {
                        options.migration_params.remove(id);
                    }
                }
            }
        }
        let next = evolution::prepare(&overlay, before, &stage.packs, &stage.docs, token, &step)?;
        result.effects.nodes_scanned += next.effects.nodes_scanned;
        result.effects.edges_scanned += next.effects.edges_scanned;
        result.effects.scan_required |= next.effects.scan_required;
        result
            .effects
            .installation_steps
            .extend(next.effects.installation_steps);
        if result.effects.nodes_scanned + result.effects.edges_scanned > limit.max_scans {
            return Err(KernelError::new(
                ErrorCode::BudgetExceeded,
                "migration scan limit",
            ));
        }
        // Retain the latest complete index rebuild. A later stage that does
        // not rebuild has already proved those rows reusable.
        if next.rebuild {
            result.rows = next.rows;
            result.rebuild = true;
            result.effects.indexes_rebuilt = next.effects.indexes_rebuilt;
        }
        for patch in next.patches {
            let PatchOp::SetComponent {
                scope,
                entity,
                comp,
                value,
            } = patch
            else {
                return Err(unsupported());
            };
            size = size.saturating_add(value.canonical_bytes().len());
            if size > limit.max_bytes {
                return Err(KernelError::new(
                    ErrorCode::BudgetExceeded,
                    "migration output limit",
                ));
            }
            overlay
                .edits
                .entry(EntityRef::Persistent { scope, id: entity })
                .or_default()
                .insert(comp, value);
        }
        before = &stage.packs;
    }
    for (entity, edits) in overlay.edits {
        let EntityRef::Persistent { scope, id } = entity else {
            return Err(unsupported());
        };
        for (comp, value) in edits {
            result.patches.push(PatchOp::SetComponent {
                scope: scope.clone(),
                entity: id.clone(),
                comp,
                value,
            });
        }
    }
    result.effects.instances_changed = result.patches.len() as u64;
    Ok(result)
}

// No intermediate derived index is exposed. Stages may only enumerate the
// authoritative graph or read an individual entity for reference checking.
struct Overlay<'a> {
    base: &'a dyn Snapshot,
    edits: BTreeMap<EntityRef, Components>,
}
fn unsupported() -> KernelError {
    KernelError::new(
        ErrorCode::GuardRejected,
        "unsupported operation on a migration snapshot",
    )
}
impl Snapshot for Overlay<'_> {
    fn revision(&self) -> Revision {
        self.base.revision()
    }
    fn locked_packs(&self) -> &[(String, u32, Hash32)] {
        self.base.locked_packs()
    }
    fn bridges(&self) -> &[BridgeSpec] {
        self.base.bridges()
    }
    fn scope_root_hash(&self, scope: &ScopeId) -> ResultOf<Option<Hash32>> {
        self.base.scope_root_hash(scope)
    }
    fn visit_entities(&self, visit: &mut EntityVisitor<'_>) -> ResultOf<()> {
        self.base.visit_entities(&mut |entity, values, generation| {
            if let Some(changes) = self.edits.get(entity) {
                let mut merged = values.clone();
                merged.extend(changes.clone());
                visit(entity, &merged, generation)
            } else {
                visit(entity, values, generation)
            }
        })
    }
    fn read_node(&self, scope: &ScopeId, id: &NodeId) -> ResultOf<Option<Node>> {
        let mut node = self.base.read_node(scope, id)?;
        if let (Some(n), Some(changes)) = (
            &mut node,
            self.edits.get(&EntityRef::Persistent {
                scope: scope.clone(),
                id: EntityId::Node(id.clone()),
            }),
        ) {
            n.components.extend(changes.clone());
        }
        Ok(node)
    }
    fn read_edge(&self, scope: &ScopeId, id: &EdgeId) -> ResultOf<Option<Edge>> {
        let mut edge = self.base.read_edge(scope, id)?;
        if let (Some(e), Some(changes)) = (
            &mut edge,
            self.edits.get(&EntityRef::Persistent {
                scope: scope.clone(),
                id: EntityId::Edge(id.clone()),
            }),
        ) {
            e.components.extend(changes.clone());
        }
        Ok(edge)
    }
    fn scan_adj(
        &self,
        _: &ScopeId,
        _: &NodeId,
        _: Direction,
        _: Option<CompTypeId>,
        _: u32,
    ) -> ResultOf<(Vec<AdjEntry>, bool)> {
        Err(unsupported())
    }
    fn read_ordered_entries(&self, _: &ScopeId, _: &str, _: &[Value]) -> ResultOf<Vec<IndexHit>> {
        Err(unsupported())
    }
    fn read_search_documents(&self, _: &ScopeId, _: &str) -> ResultOf<Vec<(EntityRef, String)>> {
        Err(unsupported())
    }
    fn read_inbox(&self, _: &ScopeId, _: u64, _: u32) -> ResultOf<Vec<DeliveryRecord>> {
        Err(unsupported())
    }
    fn read_audit(&self, _: &str) -> ResultOf<Option<Value>> {
        Err(unsupported())
    }
}
