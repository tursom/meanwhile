//! Compile value matches and ordered boolean conditions as forward jumps.
//! A case is a list of scalar literals, a single variant or an empty wildcard.
use super::*;

fn payload_type(plan: &CompiledPackSet, subject: &Ty, key: &str) -> Parsed<Ty> {
    let branches = match subject {
        Ty::Record(name) => plan.value_unions.get(name),
        _ => None,
    }
    .ok_or_else(|| bad("variant requires a non-null named union"))?;
    branches
        .get(key)
        .cloned()
        .map(Ty::Record)
        .ok_or_else(|| bad(format!("unknown union branch {key:?}")))
}

/// Only action lowering can establish that this slot and key correspond to
/// the selected arm. Never enable the projection in a recursive expression.
pub(in crate::passes) fn compile_payload(
    scope: Scope<'_>,
    plan: &CompiledPackSet,
    _doc: &BlueprintDoc,
    env: &Env,
    source: &str,
    _expected: Option<&Ty>,
    meter: &mut BudgetMeter,
) -> Check<(ExprPlan, Ty)> {
    meter.charge(BudgetKind::Bytes, source.len() as u64)?;
    let input = tokens(source).map_err(|e| *e)?;
    let ["__mw_payload", "(", name, ",", literal, ")"] = input.as_slice() else {
        return Err(*bad("expected __mw_payload(slot, \"branch\")"));
    };
    let Some((subject, slot @ SlotRef::Param(_))) = env.slots.get(*name) else {
        return Err(*bad("expected union snapshot slot"));
    };
    if !matches!(scope, Scope::Rules(_)) || !ident(name) {
        return Err(*bad("expected action union snapshot"));
    }
    let key = string(literal).map_err(|e| *e)?;
    let ty = payload_type(plan, subject, &key).map_err(|e| *e)?;
    let dst = Reg(0);
    let ops = vec![LoadSlot(dst, *slot), Member(dst, dst, key), Return(dst)];
    Ok((
        ExprPlan {
            max_ops: ops.len() as u32,
            ops,
            fields: vec![],
        },
        ty,
    ))
}

struct Variant {
    key: String,
    binder: String,
    ty: Ty,
}

#[derive(Default)]
struct Coverage {
    strings: BTreeSet<String>,
    numbers: BTreeSet<i64>,
    floats: BTreeSet<FiniteF64>,
    booleans: [bool; 2],
    null: bool,
}

impl Coverage {
    fn complete(&self, ty: &Ty, parser: &Parser<'_, '_>) -> bool {
        match ty {
            Ty::Bool => self.booleans == [true, true],
            // Only the second migration pass has the source member set.
            Ty::UnboundOld => true,
            Ty::Enum(kind) => parser
                .comparison_enums(ty.source_enum())
                .get(&kind.name)
                .is_some_and(|spec| !spec.open && spec.values == self.strings),
            // Every key was checked against this union and admitted once.
            Ty::Record(name) => parser
                .out
                .plan
                .value_unions
                .get(name)
                .is_some_and(|branches| branches.len() == self.strings.len()),
            _ => false,
        }
    }

    fn literal(&mut self, parser: &mut Parser<'_, '_>, ty: &Ty) -> Parsed<Value> {
        let token = parser.take()?;
        let (value, fresh) = match token {
            "null" if matches!(ty, Ty::Null | Ty::Optional(_)) => {
                (Value::Null, !std::mem::replace(&mut self.null, true))
            }
            "true" | "false" if *ty.required() == Ty::Bool => {
                let flag = token == "true";
                (
                    Value::Bool(flag),
                    !std::mem::replace(&mut self.booleans[flag as usize], true),
                )
            }
            _ if token == "__mw_enum" || token.starts_with(['\'', '"']) => {
                let (text, explicit) = if token == "__mw_enum" {
                    parser.expect("(")?;
                    parser.enum_symbol()?
                } else {
                    (string(token)?, None)
                };
                match ty.required() {
                    Ty::UnboundOld => {}
                    Ty::Str | Ty::Literals(_) if token != "__mw_enum" => {}
                    Ty::Enum(kind) => {
                        if let Some(name) = explicit {
                            if name != kind.name {
                                return Err(bad(format!(
                                    "expected enum {}, got {name}",
                                    kind.name
                                )));
                            }
                        }
                        if !parser
                            .comparison_enums(ty.source_enum())
                            .get(&kind.name)
                            .is_some_and(|spec| spec.values.contains(&text))
                        {
                            return Err(bad(format!(
                                "unknown match value {text:?} for {}",
                                kind.name
                            )));
                        }
                    }
                    _ if token == "__mw_enum" => {
                        return Err(bad("enum pattern requires an enum subject"))
                    }
                    _ => return Err(bad("string pattern does not match subject type")),
                }
                let fresh = self.strings.insert(text.clone());
                (Value::Str(text), fresh)
            }
            _ if *ty.required() == Ty::Float => {
                let text = if token == "-" { parser.take()? } else { token };
                if !text.as_bytes()[0].is_ascii_digit() || !text.contains(['.', 'e', 'E']) {
                    return Err(bad("expected float match pattern"));
                }
                let n = if token == "-" {
                    float_literal(&format!("-{text}"))?
                } else {
                    float_literal(text)?
                };
                (Value::Float(n), self.floats.insert(n))
            }
            _ if *ty.required() == Ty::Int => {
                let text = if token == "-" {
                    format!("-{}", parser.take()?)
                } else {
                    token.to_owned()
                };
                let n = text
                    .parse::<i64>()
                    .map_err(|_| bad("expected integer match pattern"))?;
                (Value::Int(n), self.numbers.insert(n))
            }
            _ => return Err(bad(format!("invalid match pattern {token} for {ty:?}"))),
        };
        if !fresh {
            return Err(bad("duplicate match pattern"));
        }
        Ok(value)
    }
}

impl Parser<'_, '_> {
    fn variant(&mut self, subject: &Ty, coverage: &mut Coverage) -> Parsed<Variant> {
        self.expect("(")?;
        let key = string(self.take()?)?;
        self.expect(",")?;
        let binder = string(self.take()?)?;
        self.expect(")")?;
        if !self.eat(")") {
            return Err(bad("variant binding must be the only pattern in a case"));
        }
        let ty = payload_type(self.out.plan, subject, &key)?;
        if !coverage.strings.insert(key.clone()) {
            return Err(bad(format!("duplicate match pattern {key:?}")));
        }
        self.env.check_binding(&binder)?;
        if matches!(binder.as_str(), "_" | "__mw_item") {
            return Err(bad(format!("invalid binding name {binder}")));
        }
        if self.binding(&binder).is_some()
            || self
                .env
                .index
                .is_some_and(|id| self.out.plan.comp_schemas[&id].fields.contains_key(&binder))
        {
            return Err(bad(format!("duplicate binding {binder}")));
        }
        Ok(Variant { key, binder, ty })
    }

    fn variant_arm(&mut self, variant: Variant, dst: Reg, depth: usize) -> Parsed<Ty> {
        // Only the hit path replaces the subject. Keep the payload live below
        // the arm's register stack until the whole result has been computed.
        self.out.emit(Member(dst, dst, variant.key))?;
        self.arm_bindings.push((variant.binder, variant.ty, dst));
        let result = reg(dst, 1)?;
        let ty = self.expression(result, 1, depth)?;
        self.arm_bindings.pop();
        self.out
            .emit(CallBuiltin(dst, PureBuiltin::Coalesce, vec![result]))?;
        Ok(ty)
    }

    pub(super) fn match_arms(&mut self, has_subject: bool, dst: Reg, depth: usize) -> Parsed<Ty> {
        let start = self.out.ops.len();
        let subject = if has_subject {
            let ty = self.expression(dst, 1, depth)?;
            if matches!(ty.required(), Ty::EnumSymbols(_)) {
                return Err(bad("cannot infer enum type of match subject"));
            }
            self.expect(",")?;
            Some(ty)
        } else {
            None
        };
        let packed = subject
            .as_ref()
            .and_then(|ty| packed_field(&mut self.out.ops[start..], ty));
        let mut coverage = Coverage::default();
        let mut exits = Vec::new();
        let mut result: Option<Ty> = None;
        loop {
            // All comparisons use a scratch register: a miss preserves the
            // original value in dst. Only a selected arm overwrites dst.
            let mut hits = Vec::new();
            let mut fallback = false;
            let mut variant = None;
            if let Some(ty) = &subject {
                self.expect("__mw_case")?;
                self.expect("(")?;
                fallback = self.eat(")");
                if !fallback && self.eat("__mw_variant") {
                    let pattern = self.variant(ty, &mut coverage)?;
                    let scratch = reg(dst, 1)?;
                    self.out
                        .emit(LoadConst(scratch, Value::Str(pattern.key.clone())))?;
                    self.out.emit(CallBuiltin(
                        scratch,
                        PureBuiltin::Contains,
                        vec![dst, scratch],
                    ))?;
                    hits.push(self.out.ops.len());
                    self.out.emit(JumpIfTrue(scratch, 0))?;
                    variant = Some(pattern);
                } else if !fallback {
                    let scratch = reg(dst, 1)?;
                    loop {
                        let value = coverage.literal(self, ty)?;
                        self.out.emit(match (packed, value) {
                            (Some((comp, idx)), Value::Str(member)) => {
                                EnumLiteral(scratch, comp, idx, member)
                            }
                            (_, value) => LoadConst(scratch, value),
                        })?;
                        self.out.emit(Eq(scratch, dst, scratch))?;
                        hits.push(self.out.ops.len());
                        self.out.emit(JumpIfTrue(scratch, 0))?;
                        if self.eat(")") {
                            break;
                        }
                        self.expect(",")?;
                    }
                }
                self.expect(",")?;
            }
            let miss = self.out.ops.len();
            if !fallback && has_subject {
                self.out.emit(Jump(0))?;
                let dest = self.out.pc();
                for hit in hits {
                    self.out.ops[hit] = JumpIfTrue(reg(dst, 1)?, dest);
                }
            }
            let first = match variant {
                Some(pattern) => self.variant_arm(pattern, dst, depth)?,
                None => self.expression(dst, 1, depth)?,
            };
            let (output, next) = if !has_subject && self.eat(",") {
                Ty::Bool.expect(&first)?;
                let skip = self.out.ops.len();
                self.out.emit(Jump(0))?;
                (self.expression(dst, 1, depth)?, Some(skip))
            } else {
                if !has_subject {
                    fallback = true;
                }
                (first, None)
            };
            result = Some(match result {
                None => output,
                Some(prev) => join(&prev, &output, &self.out.plan.enums)?,
            });
            if self.eat(")") {
                if !fallback {
                    let exhaustive = subject
                        .as_ref()
                        .is_some_and(|ty| coverage.complete(ty, self));
                    if !exhaustive {
                        return Err(bad(
                            "non-exhaustive match: cover all cases or add a final _",
                        ));
                    }
                    // For a proven exhaustive last arm no other result is possible.
                    self.out.ops[miss] = Jump((miss + 1) as u16);
                }
                break;
            }
            if fallback {
                return Err(bad("match wildcard must be last"));
            }
            self.expect(",")?;
            exits.push(self.out.ops.len());
            self.out.emit(Jump(0))?;
            let next_pc = self.out.pc();
            if let Some(skip) = next {
                self.out.ops[skip] = JumpIfFalse(dst, next_pc);
            } else {
                self.out.ops[miss] = Jump(next_pc);
            }
        }
        let end = self.out.pc();
        for exit in exits {
            self.out.ops[exit] = Jump(end);
        }
        Ok(result.expect("a match parses at least one arm"))
    }
}
