//! 构造器不做结构类型推断。写入位置给出名义类型，子表达式按字段递归检查。
use super::*;

impl Parser<'_, '_> {
    pub(super) fn member(&mut self, dst: Reg, ty: &Ty, key: String) -> Parsed<Ty> {
        let result = schema::member_type(self.out.plan, ty, &key)?;
        self.out.emit(Member(dst, dst, key))?;
        Ok(result)
    }

    pub(super) fn value(&mut self, dst: Reg, depth: usize, expected: Option<&Ty>) -> Parsed<Ty> {
        if depth > MAX_DEPTH {
            return Err(exhausted().into());
        }
        if self.eat("__mw_record") {
            self.expect("(")?;
            if let Some(ty @ Ty::Map(element)) = expected.map(Ty::required) {
                self.map(dst, depth, element)?;
                return Ok(ty.clone());
            }
            let Some(ty @ Ty::Record(name)) = expected.map(Ty::required) else {
                return Err(bad("record constructor requires a value component field"));
            };
            self.record(dst, depth, name)?;
            Ok(ty.clone())
        } else if self.eat("__mw_list") {
            self.expect("(")?;
            let Some(ty @ Ty::List(element)) = expected.map(Ty::required) else {
                return Err(bad("list constructor requires a list field"));
            };
            let mut items = Vec::new();
            if !self.eat(")") {
                loop {
                    let slot = reg(dst, items.len())?;
                    let actual = self.value(slot, depth + 1, Some(element))?;
                    element.expect_in(&actual, &self.out.plan.enums)?;
                    items.push(slot);
                    if self.eat(")") {
                        break;
                    }
                    self.expect(",")?;
                }
            }
            self.out.emit(MakeList(dst, items))?;
            Ok(ty.clone())
        } else {
            self.expression(dst, 1, depth)
        }
    }

    // 同一套 MakeRecord 指令物化 BTreeMap；不同之处在于所有键共享值类型，
    // 任意键合法、没有必填键或逐键默认值。空字典也由目标类型决定。
    fn map(&mut self, dst: Reg, depth: usize, element: &Ty) -> Parsed<()> {
        let mut entries = BTreeMap::new();
        if !self.eat(")") {
            loop {
                let key = string(self.take()?)?;
                self.expect(",")?;
                let slot = reg(dst, entries.len())?;
                if entries.insert(key, slot).is_some() {
                    return Err(bad("duplicate map key"));
                }
                let actual = self.value(slot, depth + 1, Some(element))?;
                element.expect_in(&actual, &self.out.plan.enums)?;
                if self.eat(")") {
                    break;
                }
                self.expect(",")?;
            }
        }
        self.out
            .emit(MakeRecord(dst, entries.into_iter().collect()))
    }

    fn record(&mut self, dst: Reg, depth: usize, name: &str) -> Parsed<()> {
        let plan = self.out.plan;
        if let Some(branches) = plan.value_unions.get(name) {
            if self.eat(")") {
                return Err(bad("expected exactly one union branch"));
            }
            let key = string(self.take()?)?;
            let target = branches
                .get(&key)
                .ok_or_else(|| bad("unknown union branch"))?;
            self.expect(",")?;
            let ty = Ty::Record(target.clone());
            let actual = self.value(dst, depth + 1, Some(&ty))?;
            ty.expect_in(&actual, &plan.enums)?;
            if !self.eat(")") {
                return Err(bad("expected exactly one union branch"));
            }
            return self.out.emit(MakeRecord(dst, vec![(key, dst)]));
        }
        let spec = plan
            .value_types
            .get(name)
            .ok_or_else(|| bad("unknown value component"))?;
        let mut entries = BTreeMap::new();
        if !self.eat(")") {
            loop {
                let key = string(self.take()?)?;
                self.expect(",")?;
                let field = spec
                    .fields
                    .get(&key)
                    .ok_or_else(|| bad(format!("undeclared field {name}.{key}")))?;
                let slot = reg(dst, entries.len())?;
                if entries.insert(key.clone(), slot).is_some() {
                    return Err(bad(format!("duplicate field {name}.{key}")));
                }
                let ty = Ty::parse(&field.ty)?;
                let actual = self.value(slot, depth + 1, Some(&ty))?;
                ty.expect_in(&actual, &plan.enums)?;
                if self.eat(")") {
                    break;
                }
                self.expect(",")?;
            }
        }
        // 默认值在构造时补齐。整值替换不能从旧对象继承未提供的字段。
        for (key, field) in &spec.fields {
            if !entries.contains_key(key) {
                let slot = reg(dst, entries.len())?;
                let value = field
                    .default_literal()?
                    .ok_or_else(|| bad(format!("missing required field {name}.{key}")))?;
                self.out
                    .meter
                    .charge(BudgetKind::Bytes, value.canonical_bytes().len() as u64)?;
                self.out.emit(LoadConst(slot, value))?;
                entries.insert(key.clone(), slot);
            }
        }
        self.out
            .emit(MakeRecord(dst, entries.into_iter().collect()))
    }
}
