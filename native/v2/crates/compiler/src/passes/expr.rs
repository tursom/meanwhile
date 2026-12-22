//! Precedence climbing with a register stack. Each subexpression writes its
//! result to `dst` and may use only higher registers as scratch. Both paths of
//! a short circuit therefore agree on the result register without a phi op.
mod canonical;
mod collections;
mod matching;
mod relations;
mod symbols;
mod syntax;
mod values;
pub(super) use canonical::normalize;
pub(super) use matching::compile_payload;
pub(super) use syntax::tokens as expression_tokens;

use super::{
    schema::{field_type, Ty},
    *,
};
use syntax::*;
use ExprOp::*;

// Debug builds keep many Result temporaries per recursive descent. Carry the
// diagnostic by pointer so even 64 inlined predicates fit the thread stack.
type Parsed<T> = Result<T, Box<KernelError>>;

fn bad(message: impl Into<String>) -> Box<KernelError> {
    Box::new(error(ErrorCode::CompileError, message))
}
fn exhausted() -> KernelError {
    error(
        ErrorCode::BudgetExceeded,
        "expression exceeds compiler limits",
    )
}

#[derive(Default, Clone)]
pub(super) struct Env {
    slots: BTreeMap<String, (Ty, SlotRef)>,
    bindings: BTreeMap<String, (Ty, Reg)>,
    pub index: Option<CompTypeId>,
    pub acc: Option<Ty>,
    pub focus_only: bool,
    params: usize,
}

impl Env {
    pub(super) fn evolution(
        fields: &BTreeMap<String, FieldSchema>,
        prefix: &str,
        meter: &mut BudgetMeter,
    ) -> Check<Self> {
        let mut env = Self::default();
        for (i, (name, field)) in fields.iter().enumerate() {
            // Repeated source/target bindings also consume compilation space,
            // even for short expressions referring to very wide schemas.
            meter.charge(BudgetKind::Bytes, (name.len() + field.ty.len() + 64) as u64)?;
            let i = u16::try_from(i).map_err(|_| exhausted())?;
            let slot = if prefix == "params" {
                SlotRef::Param(i)
            } else {
                SlotRef::EventField(i)
            };
            let mut ty = Ty::parse(&field.ty)?;
            if prefix == "old" {
                ty.mark_source();
            }
            env.slots.insert(format!("{prefix}.{name}"), (ty, slot));
        }
        Ok(env)
    }

    pub fn new(params: &Params, event: bool) -> Check<Self> {
        let mut env = Self::default();
        if !event {
            env.params = params.len();
        }
        for (i, (name, ty)) in params.iter().enumerate() {
            if !ident(name) {
                return Err(invalid(format!("invalid parameter {name}")));
            }
            let idx = u16::try_from(i).map_err(|_| exhausted())?;
            let (key, slot) = if event {
                (format!("event.{name}"), SlotRef::EventField(idx))
            } else {
                (name.clone(), SlotRef::Param(idx))
            };
            env.slots.insert(key, (Ty::parse(ty)?, slot));
        }
        Ok(env)
    }

    fn check_binding(&self, name: &str) -> Check<()> {
        // Keep expression keywords, implicit slots and step locals unambiguous
        // even when a later nested body introduces its own current node.
        if !ident(name)
            || matches!(
                name,
                "true"
                    | "false"
                    | "null"
                    | "and"
                    | "or"
                    | "not"
                    | "node"
                    | "edge"
                    | "self"
                    | "acc"
                    | "event"
                    | "start"
                    | "end"
                    | "checkpoint"
            )
        {
            return Err(invalid(format!("invalid binding name {name}")));
        }
        if self.slots.contains_key(name) {
            return Err(invalid(format!("duplicate binding {name}")));
        }
        Ok(())
    }

    pub fn bind_local(&mut self, name: &str, ty: Ty) -> Check<()> {
        self.check_binding(name)?;
        let slot = u16::try_from(self.params).map_err(|_| exhausted())?;
        self.slots.insert(name.into(), (ty, SlotRef::Param(slot)));
        self.params += 1;
        Ok(())
    }

    pub fn with_node(&self) -> Self {
        let mut inner = self.clone();
        inner.slots.remove("node");
        inner
    }

    pub fn step(&self) -> Check<Self> {
        let mut inner = self.with_node();
        for (i, (key, ty)) in [
            ("start", Ty::Int),
            ("end", Ty::Int),
            ("checkpoint", Ty::Bool),
        ]
        .into_iter()
        .enumerate()
        {
            let slot = u8::try_from(self.params + i).map_err(|_| exhausted())?;
            inner.slots.insert(key.into(), (ty, SlotRef::Local(slot)));
        }
        inner.params += 3;
        Ok(inner)
    }
}

#[derive(Clone, Copy)]
pub(super) enum Scope<'a> {
    Rules(&'a Packages<'a>),
    UnboundTransform,
    Row(&'a Env, &'a EnumTable),
    Installation,
    Selector(TargetKind),
}

pub(super) fn compile(
    scope: Scope<'_>,
    plan: &CompiledPackSet,
    doc: &BlueprintDoc,
    env: &Env,
    source: &str,
    expected: Option<&Ty>,
    meter: &mut BudgetMeter,
) -> Check<(ExprPlan, Ty)> {
    let mut out = Emitter {
        scope,
        plan,
        ops: vec![],
        fields: vec![],
        calls: BTreeSet::new(),
        index_filter: env.index.is_some(),
        in_scan: false,
        meter,
    };
    let result = out
        .parse(doc, env, source, Reg(0), 0, expected)
        .map_err(|e| *e)?;
    out.emit(Return(Reg(0))).map_err(|e| *e)?;
    // Forward-only control flow is a DAG. Compute the exact longest path,
    // including the return instruction and the jump past a choose branch.
    let mut cost = vec![0; out.ops.len()];
    for (i, op) in out.ops.iter().enumerate().rev() {
        cost[i] = 1 + match *op {
            Return(_) => 0,
            // Longest single pass. Repeated filter runs share the global VM meter.
            EdgeExists(_, _, _, _, resume) => cost[i + 1] + cost[resume as usize],
            Collect {
                project, resume, ..
            } => {
                let projection = if project == resume {
                    0
                } else {
                    cost[project as usize]
                };
                cost[i + 1] + projection + cost[resume as usize]
            }
            Jump(target) => cost[target as usize],
            JumpIfFalse(_, target) | JumpIfTrue(_, target) => {
                cost[i + 1].max(cost[target as usize])
            }
            _ => cost[i + 1],
        };
    }
    Ok((
        ExprPlan {
            ops: out.ops,
            fields: out.fields,
            max_ops: cost[0],
        },
        result,
    ))
}

struct Emitter<'a> {
    scope: Scope<'a>,
    plan: &'a CompiledPackSet,
    ops: Vec<ExprOp>,
    fields: Vec<String>,
    calls: BTreeSet<String>,
    index_filter: bool,
    in_scan: bool,
    meter: &'a mut BudgetMeter,
}

impl Emitter<'_> {
    fn emit(&mut self, op: ExprOp) -> Parsed<()> {
        if self.ops.len() >= u16::MAX as usize {
            return Err(exhausted().into());
        }
        self.ops.push(op);
        Ok(())
    }

    fn pc(&self) -> u16 {
        self.ops.len() as u16
    }

    fn parse(
        &mut self,
        doc: &BlueprintDoc,
        env: &Env,
        source: &str,
        dst: Reg,
        depth: usize,
        expected: Option<&Ty>,
    ) -> Parsed<Ty> {
        // Count each expansion, not just the unique predicate source. This
        // limits repeated tokenization and literal copying during inlining.
        self.meter.charge(BudgetKind::Bytes, source.len() as u64)?;
        let input = tokens(source)?;
        let mut parser = Parser {
            doc,
            env,
            arm_bindings: Vec::new(),
            input: &input,
            edge_filter: false,
            collection_body: false,
            out: self,
        };
        let result = parser.value(dst, depth, expected)?;
        if !parser.input.is_empty() {
            return Err(bad("unexpected trailing token"));
        }
        Ok(result)
    }
}

struct Parser<'a, 'p> {
    doc: &'a BlueprintDoc,
    env: &'a Env,
    // Parser-local: nested matches see enclosing arms, inlined callees do not.
    arm_bindings: Vec<(String, Ty, Reg)>,
    input: &'a [&'a str],
    edge_filter: bool,
    collection_body: bool,
    out: &'a mut Emitter<'p>,
}

// Specialize only a direct field read: a branch could jump past the last
// GetField of a more complex expression and leave a logical name in dst.
fn packed_field(ops: &mut [ExprOp], ty: &Ty) -> Option<(CompTypeId, FieldIdx)> {
    if !matches!(ty.required(), Ty::Enum(_)) {
        return None;
    }
    match ops {
        [LoadSlot(..) | CallBuiltin(_, PureBuiltin::Coalesce, _), GetField(d, r, c, f)] => {
            let field = (*c, *f);
            ops[1] = GetEnumField(*d, *r, *c, *f);
            Some(field)
        }
        _ => None,
    }
}

fn packed_comparison(field: &mut [ExprOp], ty: &Ty, literal: &mut [ExprOp]) {
    if let [LoadConst(reg, Value::Str(member))] = literal {
        if let Some((comp, idx)) = packed_field(field, ty) {
            literal[0] = EnumLiteral(*reg, comp, idx, std::mem::take(member));
        }
    }
}

fn reg(dst: Reg, increment: usize) -> Parsed<Reg> {
    let idx = dst.0 as usize + increment;
    if idx >= 64 {
        return Err(exhausted().into());
    }
    Ok(Reg(idx as u8))
}

impl<'a> Parser<'a, '_> {
    fn take(&mut self) -> Parsed<&'a str> {
        let (token, rest) = self
            .input
            .split_first()
            .ok_or_else(|| bad("unexpected end of expression"))?;
        self.input = rest;
        Ok(token)
    }

    fn eat(&mut self, token: &str) -> bool {
        if self.input.first() != Some(&token) {
            return false;
        }
        self.input = &self.input[1..];
        true
    }

    fn expect(&mut self, token: &str) -> Parsed<()> {
        if self.eat(token) {
            Ok(())
        } else {
            Err(bad(format!("expected {token}")))
        }
    }

    fn expression(&mut self, dst: Reg, min: u8, depth: usize) -> Parsed<Ty> {
        if depth > MAX_DEPTH {
            return Err(exhausted().into());
        }
        let start = self.out.ops.len();
        let mut ty = self.atom(dst, depth + 1)?;
        let mut compared = false;
        while let Some(&op) = self.input.first() {
            let p = precedence(op);
            if p < min {
                break;
            }
            self.take()?;
            if p <= 2 {
                Ty::Bool.expect(&ty)?;
                let jump = self.out.ops.len();
                self.out.emit(Jump(0))?;
                Ty::Bool.expect(&self.expression(dst, p + 1, depth + 1)?)?;
                let end = self.out.pc();
                self.out.ops[jump] = if op == "and" {
                    JumpIfFalse(dst, end)
                } else {
                    JumpIfTrue(dst, end)
                };
            } else {
                if p == 4 && compared {
                    return Err(bad("chained comparison"));
                }
                compared |= p == 4;
                let rhs = reg(dst, 1)?;
                let split = self.out.ops.len();
                let other = self.expression(rhs, p + 1, depth + 1)?;
                if matches!(op, "==" | "!=") {
                    let (left, right) = self.out.ops[start..].split_at_mut(split - start);
                    packed_comparison(left, &ty, right);
                    packed_comparison(right, &other, left);
                }
                let enums = self.comparison_enums(ty.source_enum() || other.source_enum());
                let (inst, result) = binary(op, dst, rhs, ty, other, enums)?;
                self.out.emit(inst)?;
                ty = result;
            }
        }
        Ok(ty)
    }

    fn comparison_enums(&self, source: bool) -> &EnumTable {
        match self.out.scope {
            Scope::Row(_, enums) if source => enums,
            _ => &self.out.plan.enums,
        }
    }

    fn atom(&mut self, dst: Reg, depth: usize) -> Parsed<Ty> {
        let name = self.take()?;
        let (value, ty) = match name {
            "(" => {
                let ty = self.expression(dst, 1, depth)?;
                self.expect(")")?;
                return Ok(ty);
            }
            "not" => {
                Ty::Bool.expect(&self.expression(dst, NOT_POWER, depth)?)?;
                self.out.emit(Not(dst, dst))?;
                return Ok(Ty::Bool);
            }
            "-" if self.eat("9223372036854775808") => (Value::Int(i64::MIN), Ty::Int),
            "-" => {
                let ty = self.expression(dst, NEG_POWER, depth)?;
                if !ty.numeric() && ty != Ty::UnboundOld {
                    return Err(bad("expected numeric operand"));
                }
                self.out.emit(Neg(dst, dst, dst))?;
                return Ok(ty);
            }
            "true" | "false" => (Value::Bool(name == "true"), Ty::Bool),
            "null" => (Value::Null, Ty::Null),
            _ if name.starts_with(['\'', '"']) => {
                let text = string(name)?;
                let ty = if self.out.plan.enums.is_empty() && self.comparison_enums(true).is_empty()
                {
                    Ty::Str
                } else {
                    Ty::Literals(Arc::new(BTreeSet::from([text.clone()])))
                };
                (Value::Str(text), ty)
            }
            _ if name.as_bytes()[0].is_ascii_digit() && name.contains(['.', 'e', 'E']) => {
                (Value::Float(float_literal(name)?), Ty::Float)
            }
            _ if name.as_bytes()[0].is_ascii_digit() => (
                Value::Int(name.parse().map_err(|_| bad("integer out of range"))?),
                Ty::Int,
            ),
            _ if self.eat("(") => return self.call(name, dst, depth),
            _ => return self.variable(name, dst),
        };
        self.out.emit(LoadConst(dst, value))?;
        Ok(ty)
    }

    fn variable(&mut self, name: &str, dst: Reg) -> Parsed<Ty> {
        // Preserve exact slot names (event.field, old.field, etc.). A dotted
        // record path is shorthand for nested, statically checked __mw_member.
        if let Some((root, path)) = name.split_once('.') {
            if !self.env.slots.contains_key(name)
                && (self.env.slots.contains_key(root) || self.binding(root).is_some())
            {
                let mut ty = self.load_variable(root, dst)?;
                for key in path.split('.') {
                    ty = self.member(dst, &ty, key.to_owned())?;
                }
                return Ok(ty);
            }
        }
        self.load_variable(name, dst)
    }

    fn binding(&self, name: &str) -> Option<(&Ty, Reg)> {
        self.arm_bindings
            .iter()
            .rev()
            .find(|(key, ..)| key == name)
            .map(|(_, ty, src)| (ty, *src))
            .or_else(|| self.env.bindings.get(name).map(|(ty, src)| (ty, *src)))
    }

    fn load_variable(&mut self, name: &str, dst: Reg) -> Parsed<Ty> {
        use SlotRef::*;
        // The filter binds its own candidate, even if a standard document
        // declared an outer parameter named `edge`. Inlined callees get their
        // own parser and retain normal parameter resolution.
        if self.edge_filter && name == "edge" {
            self.out.emit(LoadSlot(dst, CurrentEdge))?;
            return Ok(Ty::Ref(TargetKind::Edge));
        }
        if self.collection_body && name == "__mw_item" {
            self.out.emit(LoadSlot(dst, CollectionItem))?;
            return Ok(Ty::Ref(TargetKind::Node));
        }
        if let Some((ty, src)) = self.binding(name) {
            // Unary coalesce is identity even for null. No Move opcode exists.
            let ty = ty.clone();
            self.out
                .emit(CallBuiltin(dst, PureBuiltin::Coalesce, vec![src]))?;
            return Ok(ty);
        }
        if !matches!(self.out.scope, Scope::Rules(_)) {
            let binding = self.env.slots.get(name).or_else(|| match self.out.scope {
                Scope::Row(row, _) => row.slots.get(name),
                _ => None,
            });
            if let Some((ty, slot)) = binding {
                self.out.emit(LoadSlot(dst, *slot))?;
                return Ok(ty.clone());
            }
            if matches!(self.out.scope, Scope::UnboundTransform)
                && name.strip_prefix("old.").is_some_and(ident)
            {
                // This pass only validates syntax. Its plan is discarded.
                self.out.emit(LoadSlot(dst, EventField(0)))?;
                return Ok(Ty::UnboundOld);
            }
            return Err(bad(format!("unknown evolution slot {name}")));
        }
        if let Some(id) = self.env.index {
            let comp = &self.out.plan.comp_schemas[&id];
            if comp.fields.contains_key(name) {
                self.out.emit(LoadSlot(
                    dst,
                    if comp.target == TargetKind::Edge {
                        CurrentEdge
                    } else {
                        CurrentNode
                    },
                ))?;
                return self.read_field(dst, id, name);
            }
        }
        let (ty, slot) = if let Some(pair) = self.env.slots.get(name) {
            pair.clone()
        } else if self.env.focus_only {
            return Err(bad(format!("unknown guide focus variable {name}")));
        } else {
            match name {
                "node" => (Ty::Ref(TargetKind::Node), CurrentNode),
                "edge" => (Ty::Ref(TargetKind::Edge), CurrentEdge),
                "self" => (Ty::Ref(TargetKind::Any), SelfEntity),
                "acc" => (self.env.acc.clone().unwrap_or(Ty::Int), Accumulator),
                _ => return Err(bad(format!("unknown slot or field {name}"))),
            }
        };
        self.out.emit(LoadSlot(dst, slot))?;
        Ok(ty)
    }

    fn read_field(&mut self, dst: Reg, id: CompTypeId, field: &str) -> Parsed<Ty> {
        let ty = field_type(&self.out.plan.comp_schemas[&id], field)?;
        let idx = self.out.fields.len() as u16;
        self.out.fields.push(field.to_owned());
        self.out.emit(GetField(dst, dst, id, idx))?;
        Ok(ty)
    }

    fn call(&mut self, name: &str, dst: Reg, depth: usize) -> Parsed<Ty> {
        match name {
            "__mw_key" => {
                let Ty::Map(element) = self.expression(dst, 1, depth)? else {
                    return Err(bad("key lookup requires a non-null Map"));
                };
                self.expect(",")?;
                // 常量下标不多占寄存器。字符串拼接等复合键与字典分别求值一次。
                if matches!(self.input, [s, ")", ..] if s.starts_with(['"', '\''])) {
                    let key = string(self.take()?)?;
                    self.out.emit(Member(dst, dst, key))?;
                } else {
                    let key = reg(dst, 1)?;
                    Ty::Str.expect(&self.expression(key, 1, depth)?)?;
                    self.out.emit(MapGet(dst, dst, key))?;
                }
                self.expect(")")?;
                return Ok(*element);
            }
            "__mw_member" => {
                let ty = self.expression(dst, 1, depth)?;
                self.expect(",")?;
                let key = string(self.take()?)?;
                self.expect(")")?;
                return self.member(dst, &ty, key);
            }
            "__mw_record" | "__mw_list" => return Err(bad("value constructor needs a field type")),
            "__mw_payload" => return Err(bad("__mw_payload requires a selected action arm")),
            "__mw_variant" => return Err(bad("__mw_variant requires a match case")),
            "__mw_enum" => return self.enum_literal(dst),
            "__mw_collect" => return self.collection(dst, depth),
            "__mw_match" | "__mw_when" => return self.match_arms(name == "__mw_match", dst, depth),
            "__mw_source" | "__mw_target" | "__mw_exists" => {
                return self.relation(name, dst, depth)
            }
            "has" | "get" => {
                let Scope::Rules(packs) = self.out.scope else {
                    if let ("has", Scope::Selector(target)) = (name, self.out.scope) {
                        self.expect("self")?;
                        self.expect(",")?;
                        let component = self.take()?;
                        self.expect(")")?;
                        let id = evolution::selector_component(
                            self.doc,
                            self.out.plan,
                            component,
                            target,
                        )?;
                        self.out.emit(LoadSlot(dst, SlotRef::SelfEntity))?;
                        self.out.emit(HasComp(dst, dst, id))?;
                        return Ok(Ty::Bool);
                    }
                    return Err(bad("entity reads are forbidden here"));
                };
                let target = self.expression(dst, 1, depth)?;
                self.expect(",")?;
                let path = self.take()?;
                self.expect(")")?;
                let (component, field) = if name == "get" {
                    let (c, f) = path
                        .rsplit_once('.')
                        .ok_or_else(|| bad("expected Component.field"))?;
                    (c, Some(f))
                } else {
                    (path, None)
                };
                let full = packs.component(self.doc, component)?;
                let id = self.out.plan.comp_by_name[&full];
                let kind = self.out.plan.comp_schemas[&id].target;
                if target != Ty::Ref(TargetKind::Any) {
                    Ty::Ref(kind).expect(&target)?;
                }
                if let Some(f) = field {
                    return self.read_field(dst, id, f);
                }
                self.out.emit(HasComp(dst, dst, id))?;
                return Ok(Ty::Bool);
            }
            "choose" => {
                Ty::Bool.expect(&self.expression(dst, 1, depth)?)?;
                self.expect(",")?;
                let test = self.out.ops.len();
                self.out.emit(Jump(0))?;
                let yes = self.expression(dst, 1, depth)?;
                self.expect(",")?;
                let skip = self.out.ops.len();
                self.out.emit(Jump(0))?;
                self.out.ops[test] = JumpIfFalse(dst, self.out.pc());
                let no = self.expression(dst, 1, depth)?;
                self.expect(")")?;
                self.out.ops[skip] = Jump(self.out.pc());
                return join(&yes, &no, &self.out.plan.enums);
            }
            "decimal" | "rational" => {
                let text = string(self.take()?)?;
                self.expect(")")?;
                let value = if name == "decimal" {
                    Value::Decimal(text.parse().map_err(|_| bad("invalid decimal"))?)
                } else {
                    Value::Rational(text.parse().map_err(|_| bad("invalid rational"))?)
                };
                self.out.emit(LoadConst(dst, value))?;
                return Ty::parse(name).map_err(Into::into);
            }
            _ => {}
        }
        let mut types = vec![];
        let mut regs = vec![];
        if !self.eat(")") {
            loop {
                let r = reg(dst, regs.len())?;
                types.push(self.expression(r, 1, depth)?);
                regs.push(r);
                if self.eat(")") {
                    break;
                }
                self.expect(",")?;
            }
        }
        // Never silently reinterpret an existing predicate call as a cast.
        if matches!(name, "float" | "str") {
            if let Scope::Rules(packs) = self.out.scope {
                if packs
                    .resolve(self.doc, name, |d, n| {
                        d.predicates.contains_key(n) || d.capabilities.contains_key(n)
                    })
                    .is_ok()
                {
                    return self.inline(name, dst, depth, types, regs);
                }
            }
        }
        let enums =
            self.comparison_enums(name == "contains" && types.first().is_some_and(Ty::source_enum));
        if let Some((builtin, ty)) = builtin(name, &types, enums)? {
            if !matches!(self.out.scope, Scope::Rules(_))
                && matches!(builtin, PureBuiltin::MergeRankRrf)
            {
                return Err(bad("ranking is unavailable in evolution expressions"));
            }
            self.out.emit(CallBuiltin(dst, builtin, regs))?;
            return Ok(ty);
        }
        self.inline(name, dst, depth, types, regs)
    }

    fn inline(
        &mut self,
        name: &str,
        dst: Reg,
        depth: usize,
        types: Vec<Ty>,
        regs: Vec<Reg>,
    ) -> Parsed<Ty> {
        let Scope::Rules(packs) = self.out.scope else {
            return Err(bad(format!("forbidden evolution function {name}")));
        };
        let full = packs.resolve(self.doc, name, |d, n| {
            d.predicates.contains_key(n)
                || d.capabilities.contains_key(n)
                || d.natives.contains_key(n)
        })?;
        let (owner, key) = full.rsplit_once('.').unwrap();
        let doc = packs.docs[owner];
        if let Some(signature) = doc.natives.get(key) {
            let op = signature
                .resolve(&doc.pack, key)
                .ok_or_else(|| bad("unregistered native"))?;
            let ty = syntax::native_type(name, signature, &types)?;
            self.out.emit(CallBuiltin(dst, op, regs))?;
            return Ok(ty);
        }
        if !self.out.calls.insert(full.clone()) {
            return Err(Box::new(error(
                ErrorCode::CycleDetected,
                format!("recursive predicate {name}"),
            )));
        }
        let capability = doc.capabilities.contains_key(key);
        let pred = doc
            .predicates
            .get(key)
            .unwrap_or_else(|| &doc.capabilities[key]);
        let mut env = Env {
            acc: self.env.acc.clone(),
            // Inlining cannot introduce implicit node/edge/self/acc slots
            // into a condition that only has the focus frame at runtime.
            focus_only: self.env.focus_only,
            ..Env::default()
        };
        if capability && pred.params.is_empty() && types.len() == 1 {
            Ty::Ref(TargetKind::Any).expect(&types[0])?;
            env.bindings
                .insert("self".into(), (types[0].clone(), regs[0]));
        } else {
            if types.len() != pred.params.len() {
                return Err(bad("predicate arity mismatch"));
            }
            for ((param, ty), (actual, r)) in pred.params.iter().zip(types.into_iter().zip(&regs)) {
                let expected = Ty::parse(ty)?;
                expected.expect_in(&actual, &self.out.plan.enums)?;
                // Bind contextual literals to the parameter's nominal type.
                // MW also enforces declared return types via identity calls.
                let binding = match &actual {
                    Ty::Literals(_) | Ty::EnumSymbols(_) => expected.required().clone(),
                    Ty::Null | Ty::Optional(_) if matches!(expected.required(), Ty::Enum(_)) => {
                        expected
                    }
                    _ => actual,
                };
                env.bindings.insert(param.clone(), (binding, *r));
            }
        }
        let result = reg(dst, regs.len())?;
        let ty = self.out.parse(doc, &env, &pred.expr, result, depth, None)?;
        self.out.calls.remove(&full);
        if !regs.is_empty() {
            self.out
                .emit(CallBuiltin(dst, PureBuiltin::Coalesce, vec![result]))?;
        }
        Ok(ty)
    }
}
