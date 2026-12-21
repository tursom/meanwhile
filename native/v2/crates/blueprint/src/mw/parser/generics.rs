//! 有限域泛型：在声明边界按类型实参重用同一套语法分析和后续类型检查。
//! 不生成或重新词法分析字符串，不改变 blueprint/2、工作区锁或运行时值的格式。
use super::*;

const NUMBER: &[&str] = &["int", "float", "decimal", "rational"];
const TYPES: &[&str] = &[
    "int", "float", "decimal", "rational", "str", "bool", "node", "edge",
];
const MAX_ARGS: usize = 2;

// 包名前缀保持原样。短名的长度防止 Pair_int<float> 与 Pair<int,float> 一类冲突。
fn symbol(name: &str, args: &[&str], span: Span) -> PResult<String> {
    let (prefix, local) = name.split_at(name.rfind('.').map_or(0, |p| p + 1));
    let key = format!(
        "{}{}_{}_{}",
        super::super::GENERIC_PREFIX,
        local.len(),
        local,
        args.join("_")
    );
    if key.len() > 128 {
        return Err(span.error("specialization identifier exceeds 128 UTF-8 bytes"));
    }
    Ok(format!("{prefix}{key}"))
}

impl Parser<'_, '_> {
    pub(super) fn type_arg(&self, name: &str) -> Option<&'static str> {
        self.type_args.iter().find(|(n, _)| n == name).map(|x| x.1)
    }

    pub(super) fn instance_name(&self, base: &str, span: Span) -> PResult<String> {
        let args: Vec<_> = self.type_args.iter().map(|x| x.1).collect();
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
        let span = self.here().span;
        self.expect("<")?;
        let mut args = Vec::new();
        self.items(">", |p, t| {
            if args.len() == MAX_ARGS {
                return Err(t.span.error("at most two type arguments"));
            }
            let raw = p.ident()?;
            let ty = p.type_arg(raw).unwrap_or(raw);
            if !TYPES.contains(&ty) {
                return Err(t.span.error(format!("unsupported type argument {raw}")));
            }
            args.push(ty);
            Ok(())
        })?;
        if args.is_empty() {
            return Err(span.error("expected a type argument"));
        }
        symbol(base, &args, span)
    }

    pub(super) fn generic_declaration(
        &mut self,
        kind: &str,
        section: &str,
        base: &str,
        span: Span,
    ) -> PResult<()> {
        self.expect("<")?;
        let mut domains = Vec::new();
        self.items(">", |p, t| {
            if domains.len() == MAX_ARGS {
                return Err(t.span.error("at most two type parameters"));
            }
            let name = p.ident()?;
            if TYPES.contains(&name)
                || matches!(name, "number" | "ref")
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
                        .push(((*param).to_owned(), types[index % types.len()]));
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
