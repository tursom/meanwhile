use super::*;
use crate::blueprint::enum_layout_for;
use crate::indexes::Row;
use crate::BlueprintLock;
use meanwhile_blueprint::{is_identifier, BlueprintDoc, CompiledEnum, EnumTable};
use sha2::Digest;
use std::collections::BTreeSet;

// Locks store documents by pack ID, not in dependency order. Merge extensions
// after all declarations, including when loading without a compiled program.
#[derive(Default)]
struct LockEnums {
    declared: EnumTable,
    extensions: Vec<(String, Vec<String>)>,
}

impl LockEnums {
    fn collect(&mut self, doc: &mut BlueprintDoc) -> Result<(), KernelError> {
        for (name, spec) in std::mem::take(&mut doc.enums) {
            let count = spec.values.len();
            let item = CompiledEnum {
                open: spec.open,
                values: spec.values.into_iter().collect(),
            };
            let key = format!("{}.{name}", doc.pack.id);
            if !is_identifier(&name)
                || count == 0
                || item.values.len() != count
                || self.declared.insert(key, item).is_some()
            {
                return Err(invalid("invalid locked enum"));
            }
        }
        for (name, ext) in std::mem::take(&mut doc.extend_enums) {
            if ext.values.is_empty()
                || name
                    .rsplit_once('.')
                    .is_none_or(|(owner, _)| owner == doc.pack.id)
            {
                return Err(invalid("invalid locked enum extension"));
            }
            self.extensions.push((name, ext.values));
        }
        Ok(())
    }

    fn finish(mut self) -> Result<EnumTable, KernelError> {
        for (name, values) in self.extensions {
            let target = self
                .declared
                .get_mut(&name)
                .filter(|item| item.open)
                .ok_or_else(|| invalid("unknown or closed locked enum"))?;
            if values.into_iter().any(|value| !target.values.insert(value)) {
                return Err(invalid("duplicate locked enum member"));
            }
        }
        Ok(self.declared)
    }
}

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
        Self::new(packs, bridges).bind_checked(lock, Some(&packs.enums))
    }

    pub fn bind(self, lock: BlueprintLock) -> Result<Arc<Self>, KernelError> {
        self.bind_checked(lock, None)
    }

    /// Both fresh and restored locks go through these structural checks. The
    /// compiler remains responsible for verifying the program digest at use.
    fn bind_checked(
        mut self,
        lock: BlueprintLock,
        compiled: Option<&EnumTable>,
    ) -> Result<Arc<Self>, KernelError> {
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
        let mut enums = LockEnums::default();
        for raw in &lock.docs {
            let mut doc = BlueprintDoc::from_json(raw)?;
            enums.collect(&mut doc)?;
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
        let enums = enums.finish()?;
        if compiled.is_some_and(|table| table != &enums) {
            return Err(KernelError::new(
                ErrorCode::VersionConflict,
                "target enum mismatch",
            ));
        }
        // Only inherited locks may contain retired members or whole enums.
        // Without the predecessor we can verify coverage, but not their origin.
        for (name, values) in &lock.enum_layout {
            let active = enums.get(name);
            let mut seen = BTreeSet::new();
            if name
                .rsplit_once('.')
                .is_none_or(|(owner, local)| !names.contains_key(owner) || !is_identifier(local))
                || values.is_empty()
                || values
                    .iter()
                    .any(|v| v.trim().is_empty() || !seen.insert(v))
                || active.is_some_and(|spec| spec.values.iter().any(|v| !seen.contains(v)))
                || (!lock.inherited && active.is_none_or(|spec| spec.values.iter().ne(values)))
            {
                return Err(bad());
            }
        }
        if enums
            .keys()
            .any(|name| !lock.enum_layout.contains_key(name))
        {
            return Err(bad());
        }
        self.set_enum_layout(&lock.enum_layout, &enums)?;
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
        if old.enum_layout != new.enum_layout {
            let mut enums = LockEnums::default();
            for raw in &new.docs {
                enums.collect(&mut BlueprintDoc::from_json(raw)?)?;
            }
            if enum_layout_for(&enums.finish()?, Some(&old.enum_layout)) != new.enum_layout {
                return Err(invalid("incompatible blueprint enum layout"));
            }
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
