use super::*;
use crate::view::View;
use meanwhile_blueprint::{EdgeFilter, EnumTable, ExprOp, ExprPlan, ExprPlanId, Params, SlotRef};
use meanwhile_compute::GraphView;
use meanwhile_vm::{EvalContext, ScalarVm};

pub(crate) struct Frame<'a, 'v> {
    pub view: &'a View<'v>,
    pub params: &'a [Value],
    pub event: &'a [Value],
    pub node: Option<&'a EntityRef>,
    pub acc: Option<&'a Value>,
    pub overlays_complete: bool,
}
impl EvalContext for Frame<'_, '_> {
    fn param(&self, i: u16) -> Option<&Value> {
        self.params.get(i as usize)
    }
    fn event_field(&self, i: u16) -> Option<&Value> {
        self.event.get(i as usize)
    }
    fn current_node(&self) -> Option<EntityRef> {
        self.node.cloned()
    }
    fn current_edge(&self) -> Option<EntityRef> {
        self.node
            .filter(|n| {
                matches!(
                    n,
                    EntityRef::Persistent {
                        id: EntityId::Edge(_),
                        ..
                    } | EntityRef::Ephemeral {
                        id: EntityId::Edge(_),
                        ..
                    }
                )
            })
            .cloned()
    }
    fn edge_endpoints(&self, edge: EntityRef) -> Result<(EntityRef, EntityRef), KernelError> {
        self.view.visible_endpoints(&edge)?.ok_or_else(missing)
    }
    fn any_outgoing(
        &self,
        source: EntityRef,
        comp: CompTypeId,
        test: &mut dyn FnMut(&EntityRef, &EntityRef) -> Result<bool, KernelError>,
    ) -> Result<bool, KernelError> {
        let filter = EdgeFilter {
            primary_comp: Some(comp),
            ..Default::default()
        };
        // Stop paging on a match (None). Both view and filter errors propagate
        // as Some(error); neither can be mistaken for an exhausted search.
        let scan = self
            .view
            .try_adjacent(&source, Direction::Outgoing, &filter, |e| {
                if test(&e.edge, &e.dst)? {
                    Err(None)
                } else {
                    Ok(())
                }
            });
        match scan {
            Ok(_) => Ok(false),
            Err(None) => Ok(true),
            Err(Some(e)) => Err(e),
        }
    }
    fn visit_collection(
        &self,
        source: Option<(EntityRef, Direction)>,
        comp: CompTypeId,
        visit: &mut dyn FnMut(&EntityRef) -> Result<bool, KernelError>,
    ) -> Result<(), KernelError> {
        // The VM meters each visible candidate and its expression, including
        // candidates rejected by `where`. The callback has no meter for raw
        // storage misses; never expose denied rows as billable candidates.
        self.view
            .visit_collection(source, comp, self.overlays_complete, visit)
    }
    fn accumulator(&self) -> Option<&Value> {
        self.acc
    }
    fn has_comp(&self, target: EntityRef, comp: CompTypeId) -> Result<bool, KernelError> {
        Ok(self.view.component(target, comp)?.is_some())
    }
    fn get_enum_field(
        &self,
        target: EntityRef,
        comp: CompTypeId,
        field: &str,
    ) -> Result<Value, KernelError> {
        self.view
            .enum_field(&target, comp, field)?
            .ok_or_else(missing)
    }
    fn enum_literal(
        &self,
        comp: CompTypeId,
        field: &str,
        member: &str,
    ) -> Result<Value, KernelError> {
        self.view.enum_literal(comp, field, member)
    }
    fn get_field(
        &self,
        target: EntityRef,
        comp: CompTypeId,
        field: &str,
    ) -> Result<Value, KernelError> {
        let Some(Value::Map(mut fields)) = self.view.component(target, comp)? else {
            return Err(missing());
        };
        fields.remove(field).ok_or_else(missing)
    }
}

// Index maintenance and evolution may only use their local inputs. Check the
// whole plan, even if control flow would skip the offending instruction.
pub(crate) fn reject_collections(plan: &ExprPlan) -> Result<(), KernelError> {
    if plan.ops.iter().any(|op| {
        matches!(
            op,
            ExprOp::Collect { .. } | ExprOp::LoadSlot(_, SlotRef::CollectionItem)
        )
    }) {
        return Err(KernelError::new(
            ErrorCode::SchemaInvalid,
            "collection not allowed in a local expression",
        ));
    }
    Ok(())
}

#[allow(clippy::too_many_arguments)]
pub(crate) fn eval(
    packs: &CompiledPackSet,
    view: &View<'_>,
    budget: &mut BudgetMeter,
    id: ExprPlanId,
    params: &[Value],
    event: &[Value],
    node: Option<&EntityRef>,
    acc: Option<&Value>,
) -> Result<Value, KernelError> {
    Frame {
        view,
        params,
        event,
        node,
        acc,
        overlays_complete: true,
    }
    .eval(packs, budget, id)
}

impl Frame<'_, '_> {
    pub(crate) fn eval(
        &self,
        packs: &CompiledPackSet,
        budget: &mut BudgetMeter,
        id: ExprPlanId,
    ) -> Result<Value, KernelError> {
        let plan = packs.expr_plans.get(id as usize).ok_or_else(missing)?;
        ScalarVm::eval(plan, self, budget).map_err(|mut e| {
            e.span = packs.source_map.get(&id).cloned();
            e
        })
    }
}

pub(crate) fn args(
    schema: &Params,
    values: &BTreeMap<String, Value>,
    view: &View<'_>,
    budget: &mut BudgetMeter,
) -> Result<Vec<Value>, KernelError> {
    let bad = || KernelError::new(ErrorCode::SchemaInvalid, "invalid parameters");
    if !values.keys().eq(schema.keys()) {
        return Err(bad());
    }
    for ((key, value), ty) in values.iter().zip(schema.values()) {
        view.validate(value, ty)?;
        crate::checks::check_argument(view.packs(), key, value, ty, budget)?;
    }
    Ok(values.values().cloned().collect())
}

/// Validate a built-in type without a blueprint lock.
pub fn validate_value(
    value: &Value,
    ty: &str,
    visible: &impl Fn(&EntityRef) -> Result<bool, KernelError>,
) -> Result<(), KernelError> {
    validate_value_in(value, ty, &EnumTable::new(), visible)
}

/// Check a resolved schema type, using the caller's reference visibility policy.
pub fn validate_value_in(
    value: &Value,
    ty: &str,
    enums: &EnumTable,
    visible: &impl Fn(&EntityRef) -> Result<bool, KernelError>,
) -> Result<(), KernelError> {
    validate_nested(value, ty, enums, None, visible, 0)
}

/// 所有持有蓝图锁的写入入口共享同一套递归检查；无锁校验不接受记录。
pub fn validate_value_with_schema(
    value: &Value,
    ty: &str,
    packs: &CompiledPackSet,
    visible: &impl Fn(&EntityRef) -> Result<bool, KernelError>,
) -> Result<(), KernelError> {
    validate_nested(value, ty, &packs.enums, Some(packs), visible, 0)
}

fn validate_nested(
    value: &Value,
    ty: &str,
    enums: &EnumTable,
    packs: Option<&CompiledPackSet>,
    visible: &impl Fn(&EntityRef) -> Result<bool, KernelError>,
    depth: usize,
) -> Result<(), KernelError> {
    let bad = || KernelError::new(ErrorCode::SchemaInvalid, "type mismatch");
    if depth > 64 {
        return Err(KernelError::new(
            ErrorCode::BudgetExceeded,
            "value nesting limit exceeded",
        ));
    }
    if let Some(inner) = ty
        .strip_prefix("optional(")
        .and_then(|s| s.strip_suffix(')'))
    {
        return if value == &Value::Null {
            Ok(())
        } else {
            validate_nested(value, inner, enums, packs, visible, depth)
        };
    }
    match value {
        Value::Map(fields) => {
            if let Some(inner) = ty
                .strip_prefix("map(str,")
                .and_then(|s| s.strip_suffix(')'))
            {
                // 字典没有固定键集合；不能跳过子项的枚举成员、值模式与引用可见性。
                for child in fields.values() {
                    validate_nested(child, inner, enums, packs, visible, depth + 1)?;
                }
                return Ok(());
            }
            let name = ty
                .strip_prefix("record(")
                .and_then(|s| s.strip_suffix(')'))
                .ok_or_else(bad)?;
            if let Some(branches) = packs.and_then(|p| p.value_unions.get(name)) {
                if fields.len() != 1 {
                    return Err(bad());
                }
                let (key, child) = fields.first_key_value().ok_or_else(bad)?;
                let target = branches.get(key).ok_or_else(bad)?;
                return validate_nested(
                    child,
                    &format!("record({target})"),
                    enums,
                    packs,
                    visible,
                    depth + 1,
                );
            }
            let spec = packs
                .and_then(|p| p.value_types.get(name))
                .ok_or_else(bad)?;
            if fields.keys().ne(spec.fields.keys()) {
                return Err(bad());
            }
            for (key, field) in &spec.fields {
                let child = &fields[key];
                validate_nested(child, &field.ty, enums, packs, visible, depth + 1)?;
                if !field.in_bounds(child) {
                    return Err(bad());
                }
            }
        }
        Value::List(items) => {
            let inner = ty
                .strip_prefix("list(")
                .and_then(|s| s.strip_suffix(')'))
                .ok_or_else(bad)?;
            for v in items {
                validate_nested(v, inner, enums, packs, visible, depth + 1)?;
            }
        }
        Value::Ref(entity) => {
            if !visible(entity)? {
                return Err(missing());
            }
            let id = match entity {
                EntityRef::Persistent { id, .. } | EntityRef::Ephemeral { id, .. } => id,
            };
            if !matches!(
                (id, ty),
                (_, "ref" | "ref(any)")
                    | (EntityId::Edge(_), "ref(edge)")
                    | (EntityId::Node(_), "ref(node)")
            ) {
                return Err(bad());
            }
        }
        Value::Int(_) if ty == "int" => {}
        Value::Float(_) if ty == "float" => {}
        Value::Bool(_) if ty == "bool" => {}
        // `open` permits other packs to add members, not arbitrary wire values.
        Value::Str(s) if ty == "str" || enums.get(ty).is_some_and(|e| e.values.contains(s)) => {}
        Value::Decimal(_) if ty == "decimal" => {}
        Value::Rational(_) if ty == "rational" => {}
        _ => return Err(bad()),
    }
    Ok(())
}
