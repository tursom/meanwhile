use super::*;
use crate::indexes::Row;
use crate::BlueprintLock;
use meanwhile_blueprint::BlueprintDoc;
use sha2::Digest;
use std::collections::BTreeSet;

impl Metadata {
    pub fn lock_id(&self) -> Option<Hash32> {
        self.blueprint.as_ref().map(|b| b.id)
    }

    pub fn locked(
        packs: &CompiledPackSet,
        bridges: Vec<BridgeSpec>,
        lock: BlueprintLock,
    ) -> Result<Arc<Self>, KernelError> {
        if lock.layout != packs.comp_by_name || lock.digest != packs.pack_digest {
            return Err(KernelError::new(
                ErrorCode::VersionConflict,
                "target blueprint mismatch",
            ));
        }
        Self::new(packs, bridges).bind(lock)
    }

    /// Both fresh and restored locks go through these structural checks. The
    /// compiler remains responsible for verifying the program digest at use.
    pub fn bind(mut self, lock: BlueprintLock) -> Result<Arc<Self>, KernelError> {
        let bad = || invalid("inconsistent blueprint lock");
        let names: BTreeMap<_, _> = self
            .locks
            .iter()
            .map(|(id, v, _)| (id.as_str(), *v))
            .collect();
        let ids: BTreeSet<_> = lock.layout.values().copied().collect();
        if self.bridges.digest() != self.bridges_hash
            || names.len() != self.locks.len()
            || names.len() != lock.docs.len()
            || self.locks.iter().any(|(_, _, d)| *d != lock.digest)
            || lock.roots.is_empty() != names.is_empty()
            || lock.roots.iter().any(|id| !names.contains_key(id.as_str()))
            || lock.roots.windows(2).any(|pair| pair[0] >= pair[1])
            || ids.len() != lock.layout.len()
            || ids.iter().ne(self.schemas.keys())
        {
            return Err(bad());
        }
        let mut dependencies = BTreeMap::new();
        let mut components = 0;
        for raw in &lock.docs {
            let doc = BlueprintDoc::from_json(raw)?;
            if names.get(doc.pack.id.as_str()) != Some(&doc.pack.version)
                || doc
                    .requires
                    .iter()
                    .any(|dep| names.get(dep.id.as_str()) != Some(&dep.version))
            {
                return Err(bad());
            }
            for (name, spec) in doc.components {
                let id = lock
                    .layout
                    .get(&format!("{}.{name}", doc.pack.id))
                    .ok_or_else(bad)?;
                let schema = &self.schemas[id];
                if (
                    schema.target,
                    schema.edge_index,
                    schema.ephemeral,
                    schema.role,
                ) != (spec.target, spec.edge_index, spec.ephemeral, spec.role)
                    || (id.0 < CompBitset::BITS
                        && spec.target == meanwhile_blueprint::TargetKind::Node)
                {
                    return Err(bad());
                }
                components += 1;
            }
            if dependencies.insert(doc.pack.id, doc.requires).is_some() {
                return Err(bad());
            }
        }
        let mut pending = lock.roots.clone();
        while let Some(id) = pending.pop() {
            if let Some(deps) = dependencies.remove(&id) {
                pending.extend(deps.into_iter().map(|d| d.id));
            }
        }
        if !dependencies.is_empty() || components != lock.layout.len() {
            return Err(bad());
        }
        // The metadata cache is derived from compilation. Bind its exact
        // contents to every root, including the schema used for adjacency.
        let bytes = rmp_serde::to_vec(&self).map_err(|_| bad())?;
        self.blueprint = Some(Binding {
            id: lock.id(),
            metadata_hash: Hash32(Sha256::digest(bytes).into()),
            lock,
        });
        Ok(Arc::new(self))
    }

    pub fn check_successor(&self, target: &Metadata) -> Result<(), KernelError> {
        let old = &self.blueprint.as_ref().ok_or_else(crate::unsupported)?.lock;
        let new = &target
            .blueprint
            .as_ref()
            .ok_or_else(crate::unsupported)?
            .lock;
        let versions: BTreeMap<_, _> = target.locks.iter().map(|(id, v, _)| (id, v)).collect();
        if self
            .locks
            .iter()
            .any(|(id, v, _)| versions.get(id).is_none_or(|next| *next < v))
            || old
                .roots
                .iter()
                .any(|name| new.roots.binary_search(name).is_err())
            || old
                .layout
                .iter()
                .any(|(name, id)| new.layout.get(name) != Some(id))
            || self.schemas.iter().any(|(id, s)| {
                target.schemas.get(id).is_none_or(|t| {
                    (s.target, s.edge_index, s.ephemeral, s.role)
                        != (t.target, t.edge_index, t.ephemeral, t.role)
                })
            })
        {
            return Err(invalid("incompatible blueprint layout or component target"));
        }
        Ok(())
    }
}

impl Root {
    pub fn locked(
        packs: &CompiledPackSet,
        bridges: Vec<BridgeSpec>,
        lock: BlueprintLock,
    ) -> Result<Self, KernelError> {
        Ok(Self {
            revision: Revision(0),
            parent: None,
            meta: Metadata::locked(packs, bridges, lock)?,
            scopes: BTreeMap::new(),
            audit: BTreeMap::new(),
        })
    }

    pub fn migrate(
        &mut self,
        mut base: Block<Root>,
        mut changes: ScopedChangeSet,
        rebuild: bool,
        packs: &CompiledPackSet,
        loader: &mut impl Loader,
    ) -> Result<(), KernelError> {
        for patch in &changes.patches {
            let PatchOp::SetComponent { comp, .. } = patch else {
                return Err(invalid(
                    "blueprint changes only accept component assignments",
                ));
            };
            if !self.meta.schemas.contains_key(comp) {
                return Err(invalid("unknown target component"));
            }
        }
        if !base.materialized() {
            let source = Arc::make_mut(base.body.as_mut().ok_or_else(missing)?);
            source.resolve_changes(&changes, loader)?;
            self.scopes.clone_from(&source.scopes);
        }
        if rebuild {
            for scope in self.scopes.values_mut() {
                scope.fetch(loader)?;
                if !scope.indexes.is_empty() {
                    scope.edit().indexes.clear();
                }
            }
        }
        self.apply_inner(&base, &mut changes, loader, Some(packs))
    }

    pub(super) fn validate_row(
        &self,
        scope: &ScopeId,
        update: &Update<'_>,
        packs: &CompiledPackSet,
        loader: &mut impl Loader,
    ) -> Result<(), KernelError> {
        let invalid_row = || invalid("invalid blueprint index row");
        let target = match &update.row {
            Some(Row::Ordered(_)) => {
                packs
                    .indexes
                    .get(update.index)
                    .ok_or_else(invalid_row)?
                    .target_component
            }
            Some(Row::Search(_)) => {
                packs
                    .search_indexes
                    .get(update.index)
                    .ok_or_else(invalid_row)?
                    .target_component
            }
            None if packs.indexes.contains_key(update.index)
                || packs.search_indexes.contains_key(update.index) =>
            {
                return Ok(())
            }
            None => return Err(invalid_row()),
        };
        let present = match update.id {
            EntityId::Node(id) => self
                .node_at(scope, id, loader)?
                .is_some_and(|n| n.components.contains_key(&target)),
            EntityId::Edge(id) => self
                .edge_at(scope, id, loader)?
                .is_some_and(|e| e.components.contains_key(&target)),
        };
        if !present {
            return Err(invalid_row());
        }
        Ok(())
    }
}
