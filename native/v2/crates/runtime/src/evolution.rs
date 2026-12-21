//! Prepare a single blueprint transition against a pinned, immutable snapshot.
//! Only component replacements and derived index rows leave this module.
use meanwhile_blueprint::{
    BlueprintDoc, CompiledCompSchema, CompiledPackSet, FieldSchema, TargetKind,
};
use meanwhile_model::*;
use meanwhile_store::{OutboxEntry, PatchOp, Snapshot};
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, BTreeSet};

mod execute;
mod indexes;
mod plan;
#[cfg(test)]
mod tests;

type ResultOf<T> = Result<T, KernelError>;
type Fields = BTreeMap<String, Value>;
type Components = BTreeMap<CompTypeId, Value>;

#[derive(Clone, Debug, Default, Deserialize, Serialize)]
#[serde(default, deny_unknown_fields)]
pub struct Options {
    pub migration_params: BTreeMap<String, BTreeMap<String, BTreeMap<String, Scalar>>>,
    pub installation: Vec<InstallationChoice>,
    pub paths: BTreeMap<String, Vec<String>>,
    pub source_doc_ids: BTreeMap<String, String>,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(untagged)]
pub enum Scalar {
    Bool(bool),
    Int(i64),
    Float(#[serde(deserialize_with = "float_parameter")] FiniteF64),
    Str(String),
    Null,
}

// Unlike a tagged Value::Float, an untagged integer must fit the Int variant,
// not fall through to a rounded float if it exceeds i64::MAX.
fn float_parameter<'de, D: serde::Deserializer<'de>>(d: D) -> Result<FiniteF64, D::Error> {
    struct Float;
    impl serde::de::Visitor<'_> for Float {
        type Value = FiniteF64;

        fn expecting(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result {
            f.write_str("a finite floating-point parameter")
        }

        fn visit_f64<E: serde::de::Error>(self, v: f64) -> Result<Self::Value, E> {
            FiniteF64::new(v).ok_or_else(|| E::custom("non-finite parameter"))
        }
    }
    d.deserialize_any(Float)
}

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct InstallationChoice {
    pub id: String,
    pub mode: InstallationMode,
    #[serde(default)]
    pub params: BTreeMap<String, Scalar>,
    #[serde(default)]
    pub entities: Vec<Selection>,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Deserialize, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum InstallationMode {
    RulesOnly,
    Matching,
    Selected,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Selection {
    pub scope: ScopeId,
    pub kind: EntityKind,
    pub id: String,
    pub generation: u64,
}

#[derive(Clone, Copy, Debug, Deserialize, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum EntityKind {
    Node,
    Edge,
}

#[derive(Debug, Default, Serialize)]
pub struct Effects {
    pub nodes_scanned: u64,
    pub edges_scanned: u64,
    pub instances_changed: u64,
    pub instances_removed: u64,
    pub indexes_rebuilt: Vec<String>,
    pub scan_required: bool,
    /// Per fully-qualified component, for explicitly enabled installation steps.
    #[serde(skip_serializing_if = "BTreeMap::is_empty")]
    pub installation_steps: BTreeMap<String, AttachmentCounts>,
}

#[derive(Debug, Default, Serialize)]
pub struct AttachmentCounts {
    pub matched: u64,
    pub attached: u64,
    pub already_present: u64,
    pub not_matched: u64,
}

#[derive(Debug, Default)]
pub struct Prepared {
    pub patches: Vec<PatchOp>,
    pub rows: Vec<OutboxEntry>,
    pub rebuild: bool,
    pub effects: Effects,
}

fn invalid(message: impl Into<String>) -> KernelError {
    KernelError::new(ErrorCode::SchemaInvalid, message)
}

fn denied() -> KernelError {
    KernelError::new(ErrorCode::Unauthorized, "full blueprint authority required")
}

fn authorize(token: &AuthorityToken) -> ResultOf<()> {
    if token.purpose != Purpose::UserWrite
        || token.scope_grants.is_empty()
        || token.scope_grants.values().any(|grant| {
            grant.allowed_tags.is_some()
                || !grant.hidden_comps.is_empty()
                || grant
                    .redacted_fields
                    .values()
                    .any(|fields| !fields.is_empty())
                || [ActionPerm::Read, ActionPerm::Write, ActionPerm::Author]
                    .iter()
                    .any(|p| !grant.perms.contains(p))
        })
    {
        return Err(denied());
    }
    Ok(())
}

fn fits(kind: TargetKind, id: &EntityId) -> bool {
    matches!(
        (kind, id),
        (TargetKind::Any, _)
            | (TargetKind::Node, EntityId::Node(_))
            | (TargetKind::Edge, EntityId::Edge(_))
    )
}

fn charge_value(budget: &mut BudgetMeter, value: &Value) -> ResultOf<()> {
    // Account for container slots before cloning inputs. Serializing an entire
    // list just to measure it both allocates and undercounts small elements.
    let bytes = BudgetKind::Bytes;
    match value {
        Value::Str(text) => budget.charge(bytes, 9 + text.len() as u64),
        Value::List(items) => {
            budget.charge(bytes, 9 + std::mem::size_of_val(items.as_slice()) as u64)?;
            for item in items {
                charge_value(budget, item)?;
            }
            Ok(())
        }
        Value::Map(fields) => {
            budget.charge(bytes, 9)?;
            for (key, item) in fields {
                budget.charge(
                    bytes,
                    (std::mem::size_of::<(String, Value)>() + key.len()) as u64,
                )?;
                charge_value(budget, item)?;
            }
            Ok(())
        }
        _ => budget.charge(bytes, value.canonical_bytes().len() as u64),
    }
}

fn entity_bytes(entity: &EntityRef) -> u64 {
    let EntityRef::Persistent { scope, id } = entity else {
        return 0;
    };
    let len = match id {
        EntityId::Node(n) => n.0.len(),
        EntityId::Edge(e) => e.0.len(),
    };
    (scope.0.len() + len + 24) as u64
}

/// The host resolves multi-hop paths. Every hop has a fixed host budget,
/// shared across all scopes, all expressions, and the complete index output.
pub fn prepare(
    snapshot: &dyn Snapshot,
    before: &CompiledPackSet,
    after: &CompiledPackSet,
    docs: &[BlueprintDoc],
    token: &AuthorityToken,
    options: &Options,
) -> ResultOf<Prepared> {
    authorize(token)?;
    // Intermediate overlays are unpublished and have no blueprint lock.
    if snapshot.blueprint_lock().is_some() {
        crate::check_lock(snapshot, before)?;
    }
    let mut budget = BudgetMeter::new(BudgetLimit::default());
    let plan = plan::Plan::compile(before, after, docs, options, token, &mut budget)?;
    let run = Run {
        snapshot,
        before,
        after,
        token,
        plan,
        budget,
        result: Prepared::default(),
    };
    run.prepare()
}

struct Run<'a> {
    snapshot: &'a dyn Snapshot,
    before: &'a CompiledPackSet,
    after: &'a CompiledPackSet,
    token: &'a AuthorityToken,
    plan: plan::Plan,
    budget: BudgetMeter,
    result: Prepared,
}

impl Run<'_> {
    fn prepare(mut self) -> ResultOf<Prepared> {
        let writes = self.plan.writes();
        self.result.rebuild = indexes::rebuild(self.before, self.after)
            || self
                .after
                .indexes
                .values()
                .any(|i| writes.contains(&i.target_component))
            || self
                .after
                .search_indexes
                .values()
                .any(|i| writes.contains(&i.target_component));
        if self.result.rebuild {
            self.result.effects.indexes_rebuilt = [self.before, self.after]
                .into_iter()
                .flat_map(|p| p.indexes.keys().chain(p.search_indexes.keys()))
                .cloned()
                .collect::<BTreeSet<_>>()
                .into_iter()
                .collect();
        }
        self.result.effects.scan_required = self.result.rebuild || self.plan.scan;
        if self.result.effects.scan_required {
            self.snapshot
                .visit_entities(&mut |entity, old, generation| {
                    self.visit(entity, old, generation)
                })?;
            if self
                .plan
                .installations
                .iter()
                .any(|i| i.selected.as_ref().is_some_and(|m| !m.is_empty()))
            {
                return Err(KernelError::new(
                    ErrorCode::NotFound,
                    "missing selected entity",
                ));
            }
        }
        self.result.effects.instances_changed = self.result.patches.len() as u64;
        if !self.plan.counts.is_empty() {
            for (name, comp) in &self.after.comp_by_name {
                if let Some(counts) = self.plan.counts.remove(comp) {
                    self.result
                        .effects
                        .installation_steps
                        .insert(name.clone(), counts);
                }
            }
        }
        Ok(self.result)
    }

    fn visit(&mut self, entity: &EntityRef, old: &Components, generation: u64) -> ResultOf<()> {
        let EntityRef::Persistent { scope, id } = entity else {
            return Err(denied());
        };
        if !self.token.scope_grants.contains_key(scope) {
            return Err(denied());
        }
        self.budget.charge(BudgetKind::Scans, 1)?;
        self.budget
            .charge(BudgetKind::Bytes, entity_bytes(entity))?;
        match id {
            EntityId::Node(_) => {
                self.budget.charge(BudgetKind::Nodes, 1)?;
                self.result.effects.nodes_scanned += 1;
            }
            EntityId::Edge(key) => {
                self.result.effects.edges_scanned += 1;
                self.budget.charge(BudgetKind::Scans, 3)?;
                let edge = self
                    .snapshot
                    .read_edge_arc(scope, key)?
                    .ok_or_else(crate::missing)?;
                if old.is_empty()
                    || self.snapshot.read_node_arc(scope, &edge.src)?.is_none()
                    || self.snapshot.read_node_arc(scope, &edge.dst)?.is_none()
                {
                    return Err(invalid("invalid edge or missing endpoint"));
                }
            }
        }
        for (comp, value) in old {
            charge_value(&mut self.budget, value)?;
            let schema = self
                .before
                .comp_schemas
                .get(comp)
                .ok_or_else(|| invalid("unknown source component"))?;
            if !matches!(value, Value::Map(m) if m.keys().eq(schema.fields.keys())) {
                return Err(invalid("incomplete source component"));
            }
        }
        let mut new = old.clone();
        self.plan
            .migrate(self.before, self.after, old, &mut new, &mut self.budget)?;
        self.plan
            .install(self.after, entity, generation, &mut new, &mut self.budget)?;
        for (comp, value) in &new {
            let Value::Map(fields) = value else {
                return Err(invalid("invalid component value"));
            };
            let schema = &self.after.comp_schemas[comp];
            if schema.ephemeral
                || !fits(schema.target, id)
                || !schema.requires.iter().all(|c| new.contains_key(c))
            {
                return Err(invalid("invalid target or missing required component"));
            }
            if fields.keys().ne(schema.fields.keys()) {
                return Err(invalid(
                    "required field missing, supply an explicit migration",
                ));
            }
            self.validate_fields(schema, fields)?;
            crate::check_component(self.after, *comp, value, &mut self.budget)?;
            if self.result.rebuild {
                self.result.index_component(
                    self.after,
                    self.snapshot.revision(),
                    entity,
                    *comp,
                    fields,
                    &mut self.budget,
                )?;
            }
            if old.get(comp) != Some(value) {
                self.budget
                    .charge(BudgetKind::Bytes, entity_bytes(entity) + 32)?;
                charge_value(&mut self.budget, value)?;
                self.result.patches.push(PatchOp::SetComponent {
                    scope: scope.clone(),
                    entity: id.clone(),
                    comp: *comp,
                    value: value.clone(),
                });
            }
        }
        Ok(())
    }

    fn validate_fields(&mut self, schema: &CompiledCompSchema, fields: &Fields) -> ResultOf<()> {
        // 值组件和列表中的引用也必须通过同一个可见性检查。
        // A hop cannot create or delete entities, so existence is invariant.
        let budget = std::cell::RefCell::new(&mut self.budget);
        let exists = |entity: &EntityRef| {
            let EntityRef::Persistent { scope, id } = entity else {
                return Err(KernelError::new(
                    ErrorCode::EphemeralWriteForbidden,
                    "temporary reference in migration",
                ));
            };
            if !self.token.scope_grants.contains_key(scope) {
                return Err(denied());
            }
            budget.borrow_mut().charge(BudgetKind::Scans, 1)?;
            match id {
                EntityId::Node(key) => Ok(self.snapshot.read_node_arc(scope, key)?.is_some()),
                EntityId::Edge(key) => Ok(self.snapshot.read_edge_arc(scope, key)?.is_some()),
            }
        };
        for (name, field) in &schema.fields {
            let value = &fields[name];
            crate::validate_value_with_schema(value, &field.ty, self.after, &exists)?;
            if !field.in_bounds(value) {
                return Err(invalid(format!("field {name} outside target bounds")));
            }
        }
        Ok(())
    }
}
