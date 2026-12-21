//! 数值域保持有限展开；开放的值组件按使用点实例化，支持嵌套和跨文件前向声明。
//! 不生成或重新词法分析字符串，不改变 blueprint/2、工作区锁或运行时值的格式。
use super::*;

const NUMBER: &[&str] = &["int", "float", "decimal", "rational"];
const TYPES: &[&str] = &[
    "int", "float", "decimal", "rational", "str", "bool", "node", "edge",
];
const MAX_ARGS: usize = 2;

// 包成员的词法缓冲区在每个文件解析后会释放，模板只保留声明体的有效词元及原位置。
struct Template {
    span: Span,
    parameters: Vec<(String, bool)>,
    body: Vec<(String, Span, super::super::TokenKind)>,
}

struct Request {
    base: String,
    args: Vec<String>,
    span: Span,
}

#[derive(Default)]
pub(super) struct Templates {
    definitions: BTreeMap<String, Template>,
    pending: BTreeMap<String, Request>,
    done: BTreeSet<String>,
    local_conflicts: BTreeMap<String, Span>,
}

impl Unit {
    pub(super) fn instantiate(&mut self, mode: Mode<'_>) -> PResult<()> {
        let definitions = std::mem::take(&mut self.templates.definitions);
        // 单个字符串字面量也只算一个词元；单独限制重放字节，防止大默认值被大量复制。
        let mut remaining_bytes = 8usize << 20;
        for (base, template) in &definitions {
            for section in ["components", "enums"] {
                if self
                    .parsed
                    .locations
                    .contains_key(&format!("{section}.{base}"))
                {
                    return Err(template.span.error(format!("conflicting type name {base}")));
                }
            }
        }
        while let Some((name, request)) = self.templates.pending.pop_first() {
            let Some(template) = definitions.get(&request.base) else {
                continue;
            };
            self.parsed.header["value_applications"][&name] = json!({
                "template": request.base, "arguments": request.args,
            });
            if request.args.len() != template.parameters.len() {
                return Err(request.span.error(format!(
                    "{} expects {} type arguments",
                    request.base,
                    template.parameters.len()
                )));
            }
            self.generic_budget = self
                .generic_budget
                .checked_sub(template.body.len())
                .ok_or_else(|| {
                    request
                        .span
                        .error("generic expansion exceeds package budget")
                })?;
            // 先登记再展开。Tree<T> 的子项可回到自身；必填环仍由模式拓扑检查拒绝。
            self.templates.done.insert(name);
            for (text, _, _) in &template.body {
                remaining_bytes = remaining_bytes.checked_sub(text.len()).ok_or_else(|| {
                    request
                        .span
                        .error("generic expansion exceeds package byte budget")
                })?;
            }
            let tokens: Vec<_> = template
                .body
                .iter()
                .map(|(text, span, kind)| Token {
                    text: text.as_str(),
                    span: *span,
                    kind: *kind,
                })
                .collect();
            let mut parser = Parser::new(&tokens, self, mode)?;
            for ((param, numeric), arg) in template.parameters.iter().zip(request.args) {
                if *numeric && !NUMBER.contains(&arg.as_str()) {
                    return Err(request.span.error(format!("{param} requires a number")));
                }
                parser.type_args.push((param.clone(), arg));
            }
            parser.named_declaration(
                "component",
                "value_types",
                &request.base,
                template.span,
                false,
            )?;
            parser.unit.parsed.locations.append(&mut parser.pending);
        }
        // 等前向声明及实例中的局部定义都收齐再判定，避免静默绑定到同名的包级类型。
        for (path, span) in &self.templates.local_conflicts {
            if self.parsed.locations.contains_key(path) {
                return Err(span.error(
                    "type argument conflicts with a local component; use a top-level type",
                ));
            }
        }
        Ok(())
    }
}

// 旧的基础类型实例名不变。复合实参用长度分隔，非标识符字符转义，
// 以免 A_B<C>、A<B_C> 或不同包的同名类型占用同一个槽。
fn argument_key(args: &[&str]) -> String {
    if args.iter().all(|arg| TYPES.contains(arg)) {
        return args.join("_");
    }
    let mut key = String::from("v");
    for &arg in args {
        let encoded = if is_ident(arg) {
            format!("i{arg}")
        } else if arg.split('.').all(is_ident) {
            // 限定名按段长分隔，避免多层组合时对内部下划线反复转义。
            let mut text = String::from("q");
            for part in arg.split('.') {
                text.push_str(&format!("{}_{part}", part.len()));
            }
            text
        } else {
            let mut text = String::from("t");
            for c in arg.chars() {
                if c.is_ascii_alphanumeric() {
                    text.push(c);
                } else {
                    text.push_str(&format!("_{:x}_", c as u32));
                }
            }
            text
        };
        key.push_str(&format!("{}_{encoded}", encoded.len()));
    }
    key
}

// 包名前缀保持原样。短名的长度防止 Pair_int<float> 与 Pair<int,float> 一类冲突。
pub(in crate::mw) fn symbol(name: &str, args: &[&str], span: Span) -> PResult<String> {
    let (prefix, local) = name.split_at(name.rfind('.').map_or(0, |p| p + 1));
    let key = format!(
        "{}{}_{}_{}",
        super::super::GENERIC_PREFIX,
        local.len(),
        local,
        argument_key(args)
    );
    if key.len() > 128 {
        return Err(span.error("specialization identifier exceeds 128 UTF-8 bytes"));
    }
    Ok(format!("{prefix}{key}"))
}

impl Parser<'_, '_> {
    pub(super) fn type_arg(&self, name: &str) -> Option<&str> {
        self.type_args
            .iter()
            .find(|(n, _)| n == name)
            .map(|x| x.1.as_str())
    }

    pub(super) fn instance_name(&self, base: &str, span: Span) -> PResult<String> {
        let args: Vec<_> = self.type_args.iter().map(|x| x.1.as_str()).collect();
        symbol(base, &args, span)
    }

    // 只有完整的 <...>( 才是调用；不能把比较表达式 x < y 当作泛型。
    pub(super) fn generic_call(&self) -> bool {
        if self.text() != "<" {
            return false;
        }
        let mut at = 1;
        while is_ident(self.peek(at).text) {
            at += 1;
            if self.peek(at).text != "," {
                break;
            }
            at += 1;
        }
        self.peek(at).text == ">" && self.peek(at + 1).text == "("
    }

    pub(super) fn specialization(&mut self, base: &str) -> PResult<String> {
        self.specialization_at(base, 0, false)
    }

    // 同一特化由全包共享；局部名没有跨作用域身份，不能用短名作为共享实例的参数。
    pub(super) fn guard_argument_scope(&mut self, arg: &str) -> PResult<()> {
        let Some(scope) = self.field_scope.as_deref() else {
            return Ok(());
        };
        let (_, arg) = super::super::value_leaf(arg);
        if !is_ident(arg) || TYPES.contains(&arg) || arg.starts_with(super::super::GENERIC_PREFIX) {
            return Ok(());
        }
        let span = self.here().span;
        let mut owner = Some(scope);
        while let Some(current) = owner {
            let path = format!("value_types.{current}::{arg}");
            self.unit.qualifier_budget = self
                .unit
                .qualifier_budget
                .checked_sub(path.len())
                .ok_or_else(|| span.error("type argument scope budget exceeded"))?;
            self.unit
                .templates
                .local_conflicts
                .entry(path)
                .or_insert(span);
            owner = current.rsplit_once("::").map(|(parent, _)| parent);
        }
        Ok(())
    }

    pub(super) fn specialization_at(
        &mut self,
        base: &str,
        depth: usize,
        value_position: bool,
    ) -> PResult<String> {
        let span = self.here().span;
        if depth >= 16 {
            return Err(span.error("type argument nesting limit exceeded"));
        }
        self.expect("<")?;
        let mut args = Vec::new();
        self.items(">", |p, t| {
            if args.len() == MAX_ARGS {
                return Err(t.span.error("at most two type arguments"));
            }
            let ty = p.nested_type(depth + 1)?;
            args.push(match ty.as_str() {
                "ref(node)" => "node".to_owned(),
                "ref(edge)" => "edge".to_owned(),
                _ => ty,
            });
            Ok(())
        })?;
        if args.is_empty() {
            return Err(span.error("expected a type argument"));
        }
        if self.probing_template {
            // 模板内的二次应用先作为占位符导出，待调用方实参确定后再生成最终名称。
            let types = args.iter().map(String::as_str).collect::<Vec<_>>();
            let symbol = symbol(base, &types, span)?;
            let kind = if value_position { "type" } else { "call" };
            let (package, local) = symbol
                .rsplit_once('.')
                .map_or((String::new(), symbol.as_str()), |(pack, name)| {
                    (argument_key(&[pack]), name)
                });
            let suffix = local.strip_prefix(super::super::GENERIC_PREFIX).unwrap();
            let key = format!("__mw_generic_recipe_{kind}_{package}_{suffix}");
            let item = json!({"template": base, "arguments": args});
            self.unit.parsed.header["value_applications"][&key] = item;
            return Ok(key);
        }
        if value_position {
            for arg in &args {
                self.guard_argument_scope(arg)?;
            }
            if let Some((owner, _)) = base.rsplit_once('.') {
                let caller = self.unit.parsed.header["pack"]["id"].as_str().unwrap_or("");
                for arg in &mut args {
                    *arg = super::super::value_argument(arg, caller, owner);
                }
            }
        }
        let types: Vec<_> = args.iter().map(String::as_str).collect();
        let key = symbol(base, &types, span)?;
        if value_position && base.contains('.') {
            self.unit.parsed.header["value_applications"][&key] =
                json!({"template":base,"arguments":args});
            self.pending
                .entry(format!("value_applications.{key}"))
                .or_insert(span);
        } else if value_position && !self.unit.templates.done.contains(&key) {
            self.unit
                .templates
                .pending
                .entry(key.clone())
                .or_insert_with(|| Request {
                    base: base.to_owned(),
                    args,
                    span,
                });
        }
        Ok(key)
    }

    pub(super) fn generic_declaration(
        &mut self,
        kind: &str,
        section: &str,
        base: &str,
        span: Span,
    ) -> PResult<()> {
        if kind == "component" && base == "Map" {
            return Err(span.error("Map is a built-in type"));
        }
        self.expect("<")?;
        let mut domains = Vec::new();
        self.items(">", |p, t| {
            if domains.len() == MAX_ARGS {
                return Err(t.span.error("at most two type parameters"));
            }
            let name = p.ident()?;
            if TYPES.contains(&name)
                || matches!(name, "number" | "ref" | "Map")
                || declarations::reserved(name)
                || domains.iter().any(|(n, _)| *n == name)
            {
                return Err(t
                    .span
                    .error(format!("duplicate or reserved type parameter {name}")));
            }
            let types = if p.eat(":") {
                p.expect("number")?;
                NUMBER
            } else {
                TYPES
            };
            domains.push((name, types));
            Ok(())
        })?;
        if domains.is_empty() {
            return Err(span.error("expected a type parameter"));
        }
        if kind == "component" && self.text() == "{" && domains.iter().any(|(_, d)| *d == TYPES) {
            // 解析一次结构化模板，保留编辑器角色、重名检查和位置，但不分配运行时槽位。
            self.mark_declaration("value_types", base, span)?;
            let start = self.pos;
            let mut scratch = Unit::new(span);
            scratch.parsed.header["pack"] = self.unit.parsed.header["pack"].clone();
            let mut probe = Parser::new(self.tokens, &mut scratch, self.mode)?;
            probe.pos = start;
            probe.probing_template = true;
            probe.source_items = self.source_items.as_deref_mut();
            probe.type_args = domains
                .iter()
                .map(|(p, _)| ((*p).to_owned(), (*p).to_owned()))
                .collect();
            let result = probe.fields(&format!("value_types.{base}"), 0);
            self.pos = probe.pos;
            let schema = result?;
            for (param, _) in &domains {
                if !probe.used_parameters.contains(*param) {
                    return Err(span.error(format!("unused type parameter {param}")));
                }
            }
            // 标准文档保留结构化模板，不能依靠调用方重读库源码。局部路径相对模板根。
            self.pending.append(&mut probe.pending);
            let mut locals = Object::new();
            for local in scratch.parsed.declarations {
                locals.insert(
                    local.name[base.len() + 2..].to_owned(),
                    Node::Object(local.spec),
                );
            }
            if let Some(apps) = scratch.parsed.header["value_applications"].as_object() {
                for (key, value) in apps {
                    self.unit.parsed.header["value_applications"][key] = value.clone();
                }
            }
            let mut spec = object([
                (
                    "parameters",
                    plain(json!(domains.iter().map(|(p, _)| p).collect::<Vec<_>>())),
                ),
                ("body", Node::Object(schema)),
            ]);
            if !locals.is_empty() {
                spec.insert("locals".into(), Node::Object(locals));
            }
            let numeric: BTreeSet<_> = domains
                .iter()
                .filter(|(_, d)| *d == NUMBER)
                .map(|(p, _)| p)
                .collect();
            if !numeric.is_empty() {
                spec.insert("numeric".into(), plain(json!(numeric)));
            }
            self.mark_declaration("value_templates", base, span)?;
            self.unit.parsed.declarations.push(Declaration {
                section: "value_templates".into(),
                name: base.into(),
                spec,
            });
            let body = self.tokens[start..self.pos]
                .iter()
                .map(|t| (t.text.to_owned(), t.span, t.kind))
                .collect();
            let parameters = domains
                .into_iter()
                .map(|(p, d)| (p.to_owned(), d == NUMBER))
                .collect();
            self.unit.templates.definitions.insert(
                base.to_owned(),
                Template {
                    span,
                    parameters,
                    body,
                },
            );
            return Ok(());
        }
        let count: usize = domains.iter().map(|(_, d)| d.len()).product();
        let start = self.pos;
        // 所有合法实例都检查，包括从未被调用的类型组合。每个包的总展开有独立预算。
        // 只给编辑器记录一次源码位置，解析失败时同样恢复类型作用域和跟踪状态。
        let mut trace = None;
        let result = (|| {
            for instance in 0..count {
                let mut index = instance;
                for (param, types) in &domains {
                    self.type_args
                        .push(((*param).to_owned(), types[index % types.len()].to_owned()));
                    index /= types.len();
                }
                self.pos = start;
                self.named_declaration(kind, section, base, span, instance == 0)?;
                self.type_args.clear();
                if instance == 0 {
                    let cost = (self.pos - start).saturating_mul(count);
                    self.unit.generic_budget =
                        self.unit.generic_budget.checked_sub(cost).ok_or_else(|| {
                            span.error("generic expansion exceeds package budget")
                        })?;
                    trace = self.source_items.take();
                }
            }
            Ok(())
        })();
        self.type_args.clear();
        if trace.is_some() {
            self.source_items = trace;
        }
        result
    }
}
