//! Suppress a partition before opening its index if the key, membership
//! predicate or search document depends on inaccessible fields.
use super::*;
use meanwhile_blueprint::{CompiledIndexSpec, CompiledSearchSpec, ExprOp};
use meanwhile_index::IndexPageReader;
use meanwhile_model::IndexHit;

fn field_allowed(g: &ScopeGrant, comp: CompTypeId, name: &str) -> bool {
    !g.hidden_comps.contains(&comp)
        && !g
            .redacted_fields
            .get(&comp)
            .is_some_and(|fields| fields.contains(name))
}

fn search_allowed(g: &ScopeGrant, spec: &CompiledSearchSpec) -> bool {
    !g.hidden_comps.contains(&spec.target_component)
        && spec
            .fields
            .iter()
            .all(|field| field_allowed(g, spec.target_component, field))
}

impl View<'_> {
    pub(crate) fn search_scopes(&self, index: &str) -> Vec<ScopeId> {
        let Some(spec) = self.inner.packs.search_indexes.get(index) else {
            return vec![];
        };
        self.inner
            .token
            .scope_grants
            .iter()
            .filter(|(_, g)| g.perms.contains(&ActionPerm::Read) && search_allowed(g, spec))
            .map(|(scope, _)| scope.clone())
            .collect()
    }

    fn ordered_allowed(&self, g: &ScopeGrant, spec: &CompiledIndexSpec) -> bool {
        if g.hidden_comps.contains(&spec.target_component)
            || !spec
                .order_by
                .iter()
                .all(|name| field_allowed(g, spec.target_component, name))
        {
            return false;
        }
        let Some(id) = spec.filter_expr else {
            return true;
        };
        let Some(plan) = self.inner.packs.expr_plans.get(id as usize) else {
            return false;
        };
        if crate::eval::reject_collections(plan).is_err() {
            return false;
        }
        plan.ops.iter().all(|op| match op {
            ExprOp::HasComp(_, _, comp) => !g.hidden_comps.contains(comp),
            ExprOp::GetField(_, _, comp, i) | ExprOp::GetEnumField(_, _, comp, i) => plan
                .fields
                .get(usize::from(*i))
                .is_some_and(|name| field_allowed(g, *comp, name)),
            _ => true,
        })
    }

    fn live_row(&self, scope: &ScopeId, entity: &EntityRef) -> Result<bool, KernelError> {
        Ok(
            matches!(entity, EntityRef::Persistent {scope: owner, ..} if owner == scope)
                && self.visible(entity)?,
        )
    }

    // Replacing a hidden value in a key would still disclose its position or
    // prefix match. Reject the entire key before it reaches the merge/limit.
    pub(crate) fn readable_key<'a>(
        &self,
        items: impl IntoIterator<Item = &'a Value>,
    ) -> Result<bool, KernelError> {
        for value in items {
            let visible = match value {
                Value::Ref(entity) => self.visible(entity)?,
                Value::List(values) => self.readable_key(values)?,
                Value::Map(fields) => self.readable_key(fields.values())?,
                _ => true,
            };
            if !visible {
                return Ok(false);
            }
        }
        Ok(true)
    }
}

impl IndexPageReader for View<'_> {
    fn read_ordered_entries(
        &self,
        scope: &ScopeId,
        index_name: &str,
        prefix: &[Value],
    ) -> Result<Vec<IndexHit>, KernelError> {
        let Some(g) = grant(self.inner.token, scope) else {
            return Ok(vec![]);
        };
        let Some(spec) = self.inner.packs.indexes.get(index_name) else {
            return Ok(vec![]);
        };
        if !self.ordered_allowed(g, spec) || !self.readable_key(prefix)? {
            return Ok(vec![]);
        }
        let mut result = Vec::new();
        for hit in self
            .inner
            .snapshot
            .read_ordered_entries(scope, index_name, prefix)?
        {
            if self.live_row(scope, &hit.entity)? && self.readable_key(&hit.sort_key)? {
                result.push(hit);
            }
        }
        Ok(result)
    }

    fn read_search_documents(
        &self,
        scope: &ScopeId,
        search_name: &str,
    ) -> Result<Vec<(EntityRef, String)>, KernelError> {
        let Some(g) = grant(self.inner.token, scope) else {
            return Ok(vec![]);
        };
        let Some(spec) = self.inner.packs.search_indexes.get(search_name) else {
            return Ok(vec![]);
        };
        if !search_allowed(g, spec) {
            return Ok(vec![]);
        }
        let mut result = Vec::new();
        for (entity, document) in self
            .inner
            .snapshot
            .read_search_documents(scope, search_name)?
        {
            if self.live_row(scope, &entity)? {
                result.push((entity, document));
            }
        }
        Ok(result)
    }
}
