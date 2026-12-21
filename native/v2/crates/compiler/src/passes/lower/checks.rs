//! 规则在类型定义处编译一次；字段沿用参数表的稳定键序，不能捕获调用方环境。
use super::*;

impl Lower<'_, '_> {
    pub(super) fn checks(&mut self) -> Check<()> {
        let doc = self.doc;
        for (name, spec) in &doc.components {
            if !spec.checks.is_empty() {
                let id = self.component(name)?;
                let checks =
                    self.compile_checks(&format!("components.{name}"), &spec.fields, &spec.checks)?;
                self.plan.component_checks.insert(id, checks);
            }
        }
        for (name, spec) in &doc.value_types {
            if !spec.checks.is_empty() {
                let checks = self.compile_checks(
                    &format!("value_types.{name}"),
                    &spec.fields,
                    &spec.checks,
                )?;
                self.plan
                    .value_checks
                    .insert(format!("{}.{name}", doc.pack.id), checks);
            }
        }
        Ok(())
    }

    fn compile_checks(
        &mut self,
        path: &str,
        fields: &BTreeMap<String, FieldSchema>,
        rules: &BTreeMap<String, ExprAst>,
    ) -> Check<BTreeMap<String, ExprPlanId>> {
        let params = fields
            .iter()
            .map(|(key, field)| (key.clone(), field.ty.clone()))
            .collect();
        let env = Env::new(&params, false).map_err(|e| at(e, self.doc, path))?;
        let mut checks = BTreeMap::new();
        for (name, source) in rules {
            let key = format!("{path}.checks.{name}");
            if !ident(name) {
                return Err(at(invalid("invalid check name"), self.doc, &key));
            }
            let id = self.typed(&env, &key, source, Ty::Bool)?;
            // 普通 fn 可以读图。检查内联后的每条指令（含短路分支），新指令默认拒绝。
            if !self.plan.expr_plans[id as usize]
                .ops
                .iter()
                .all(candidate_only)
            {
                return Err(at(
                    invalid(format!("check {name} may only read candidate fields")),
                    self.doc,
                    &key,
                ));
            }
            checks.insert(name.clone(), id);
        }
        Ok(checks)
    }
}

fn candidate_only(op: &ExprOp) -> bool {
    use ExprOp::*;
    matches!(
        op,
        LoadConst(..)
            | LoadSlot(_, SlotRef::Param(_))
            | Member(..)
            | MapGet(..)
            | Add(..)
            | Sub(..)
            | Mul(..)
            | Div(..)
            | Mod(..)
            | Neg(..)
            | Eq(..)
            | Ne(..)
            | Lt(..)
            | Le(..)
            | Gt(..)
            | Ge(..)
            | Not(..)
            | JumpIfFalse(..)
            | JumpIfTrue(..)
            | Jump(..)
            | CallBuiltin(..)
            | Return(..)
    )
}
