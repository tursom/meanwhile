//! 候选值约束是同步写入条件。调用者先完成授权、默认值合并、类型和引用校验，
//! 再在发布到工作集之前检查完整组件；不从旧快照或实体视图中取任何一个字段。
use super::*;
use meanwhile_blueprint::{ExprPlanId, FieldSchema};
use meanwhile_vm::{EvalContext, ScalarVm};

type Fields = BTreeMap<String, Value>;
type Rules = BTreeMap<String, ExprPlanId>;
type Check = Result<(), KernelError>;

fn invalid() -> KernelError {
    KernelError::new(ErrorCode::SchemaInvalid, "invalid check input")
}

// 帧只借用当前对象。即使计划来自不匹配的工具链，也没有读取图或事件的能力。
struct Candidate<'a>(Vec<&'a Value>);

impl EvalContext for Candidate<'_> {
    fn param(&self, idx: u16) -> Option<&Value> {
        self.0.get(usize::from(idx)).copied()
    }
    fn event_field(&self, _: u16) -> Option<&Value> {
        None
    }
    fn current_node(&self) -> Option<EntityRef> {
        None
    }
    fn current_edge(&self) -> Option<EntityRef> {
        None
    }
    fn accumulator(&self) -> Option<&Value> {
        None
    }
    fn has_comp(&self, _: EntityRef, _: CompTypeId) -> Result<bool, KernelError> {
        Err(invalid())
    }
    fn get_field(&self, _: EntityRef, _: CompTypeId, _: &str) -> Result<Value, KernelError> {
        Err(invalid())
    }
}

/// 宿主初始化、动作、直接编辑、演进和覆盖层使用相同的规则与计量方式。
pub fn check_component(
    packs: &CompiledPackSet,
    id: CompTypeId,
    value: &Value,
    budget: &mut BudgetMeter,
) -> Check {
    let rules = packs.component_checks.get(&id);
    if rules.is_none() && packs.value_checks.is_empty() {
        return Ok(());
    }
    let schema = packs.comp_schemas.get(&id).ok_or_else(invalid)?;
    let Value::Map(fields) = value else {
        return Err(invalid());
    };
    let mut cx = Checks {
        packs,
        budget,
        path: String::new(),
    };
    cx.object(fields, &schema.fields, rules, 0)
        .map_err(|mut e| {
            // 仅失败时反查名称，避免成功路径扫描整个组件目录。
            if let Some((name, _)) = packs.comp_by_name.iter().find(|(_, key)| **key == id) {
                e.message = format!("{name}{}: {}", cx.path, e.message);
            }
            e
        })
}

pub(crate) fn check_argument(
    packs: &CompiledPackSet,
    key: &str,
    value: &Value,
    ty: &str,
    budget: &mut BudgetMeter,
) -> Check {
    if packs.value_checks.is_empty() || !ty.contains("record(") {
        return Ok(());
    }
    let mut cx = Checks {
        packs,
        budget,
        path: key.to_owned(),
    };
    cx.child(value, ty, 0).map_err(|mut e| {
        e.message = format!("{}: {}", cx.path, e.message);
        e
    })
}

struct Checks<'a> {
    packs: &'a CompiledPackSet,
    budget: &'a mut BudgetMeter,
    path: String,
}

impl Checks<'_> {
    fn object(
        &mut self,
        fields: &Fields,
        schema: &BTreeMap<String, FieldSchema>,
        rules: Option<&Rules>,
        depth: usize,
    ) -> Check {
        if fields.keys().ne(schema.keys()) {
            return Err(invalid());
        }
        // 不把记录展平。字段按键序、列表按元素序逐层检查；异常返回时保留精确路径。
        if !self.packs.value_checks.is_empty() {
            for (key, spec) in schema {
                if spec.ty.contains("record(") {
                    let start = self.path.len();
                    self.path.push('.');
                    self.path.push_str(key);
                    self.child(&fields[key], &spec.ty, depth + 1)?;
                    self.path.truncate(start);
                }
            }
        }
        let Some(rules) = rules else {
            return Ok(());
        };
        self.budget.charge(
            BudgetKind::Bytes,
            (fields.len() * std::mem::size_of::<&Value>()) as u64,
        )?;
        let frame = Candidate(fields.values().collect());
        for (name, id) in rules {
            let plan = self
                .packs
                .expr_plans
                .get(*id as usize)
                .ok_or_else(invalid)?;
            let outcome = ScalarVm::eval(plan, &frame, self.budget);
            let mut error = match outcome {
                Ok(Value::Bool(true)) => continue,
                Ok(Value::Bool(false)) => KernelError::new(ErrorCode::SchemaInvalid, "rejected"),
                Ok(_) => invalid(),
                Err(e) => e,
            };
            error.message = format!("check {name}: {}", error.message);
            error.span = self.packs.source_map.get(id).cloned();
            return Err(error);
        }
        Ok(())
    }

    fn child(&mut self, value: &Value, ty: &str, depth: usize) -> Check {
        if depth > 64 {
            return Err(KernelError::new(
                ErrorCode::BudgetExceeded,
                "value nesting limit exceeded",
            ));
        }
        self.budget.charge(BudgetKind::Scans, 1)?;
        let ty = ty
            .strip_prefix("optional(")
            .and_then(|t| t.strip_suffix(')'))
            .unwrap_or(ty);
        match value {
            // 缺失必填字段及非法 null 已由结构校验拒绝。
            Value::Null => Ok(()),
            Value::List(items) => {
                let inner = ty
                    .strip_prefix("list(")
                    .and_then(|t| t.strip_suffix(')'))
                    .ok_or_else(invalid)?;
                for (index, item) in items.iter().enumerate() {
                    let start = self.path.len();
                    self.path.push_str(&format!("[{index}]"));
                    self.child(item, inner, depth + 1)?;
                    self.path.truncate(start);
                }
                Ok(())
            }
            Value::Map(fields) => {
                if let Some(inner) = ty
                    .strip_prefix("map(str,")
                    .and_then(|s| s.strip_suffix(')'))
                {
                    // 键来自请求，可能含隐私信息；诊断仅报告稳定键序中的位置，不回显键。
                    for (index, child) in fields.values().enumerate() {
                        let start = self.path.len();
                        self.path.push_str(&format!("[#{index}]"));
                        self.child(child, inner, depth + 1)?;
                        self.path.truncate(start);
                    }
                    return Ok(());
                }
                let name = ty
                    .strip_prefix("record(")
                    .and_then(|t| t.strip_suffix(')'))
                    .ok_or_else(invalid)?;
                if let Some(branches) = self.packs.value_unions.get(name) {
                    if fields.len() != 1 {
                        return Err(invalid());
                    }
                    let (key, child) = fields.first_key_value().ok_or_else(invalid)?;
                    let target = branches.get(key).ok_or_else(invalid)?;
                    let start = self.path.len();
                    self.path.push('.');
                    self.path.push_str(key);
                    self.child(child, &format!("record({target})"), depth + 1)?;
                    self.path.truncate(start);
                    return Ok(());
                }
                let spec = self.packs.value_types.get(name).ok_or_else(invalid)?;
                self.object(
                    fields,
                    &spec.fields,
                    self.packs.value_checks.get(name),
                    depth,
                )
            }
            _ => Err(invalid()),
        }
    }
}
