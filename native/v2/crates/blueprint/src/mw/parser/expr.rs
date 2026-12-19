use super::*;

// The parser's call depth bounds nested operands, not left-associative chains.
// Track height while building too, including the receiver of every selector,
// so later walks (and dropping an incomplete tree) stay bounded.
struct Tree {
    expr: Expr,
    height: usize,
}

impl Tree {
    fn new(span: Span, kind: &'static str, name: impl Into<String>) -> Self {
        Self {
            expr: Expr {
                span,
                kind,
                name: name.into(),
                args: Vec::with_capacity(match kind {
                    "literal" | "var" | "call" => 0,
                    "binary" => 2,
                    _ => 1,
                }),
                keys: Vec::new(),
            },
            height: 0,
        }
    }

    fn push(&mut self, child: Tree) -> PResult<()> {
        if child.height >= MAX_DEPTH {
            return Err(self.expr.span.error("source nesting limit exceeded"));
        }
        self.height = self.height.max(1 + child.height);
        self.expr.args.push(child.expr);
        Ok(())
    }
}

impl Parser<'_, '_> {
    fn named_argument(&self) -> bool {
        if !is_ident(self.text()) || self.peek(1).text != ":" {
            return false;
        }
        // f(x:C.field) selects C, whereas f(k: event.x) supplies a label.
        // A qualified function, unlike a component, ends in ::name(.
        let mut i = 2;
        let next = self.peek(i).text;
        if next == "event" || !is_ident(next) || !matches!(self.peek(i + 1).text, "." | "::") {
            return true;
        }
        while self.peek(i + 1).text == "." && is_ident(self.peek(i + 2).text) {
            i += 2;
        }
        self.peek(i + 1).text == "::" && self.peek(i + 3).text == "("
    }

    fn arguments(&mut self, call: &mut Tree, positional: bool, depth: usize) -> PResult<()> {
        self.note(SourceRole::Arguments);
        self.expect("(")?;
        let mut seen = BTreeSet::new();
        let mut last = self.here().span;
        self.items(")", |p, t| {
            last = t.span;
            if !positional && p.named_argument() {
                p.note(SourceRole::ArgumentLabel);
                let key = p.ident()?;
                p.expect(":")?;
                if !seen.insert(key) {
                    return Err(t.span.error(format!("duplicate argument {key}")));
                }
                call.expr.keys.push(key.to_owned());
            }
            call.push(p.expression(1, depth + 1)?)
        })?;
        if !seen.is_empty() && seen.len() != call.expr.args.len() {
            return Err(last.error("cannot mix positional and named arguments"));
        }
        Ok(())
    }

    fn primary(&mut self, depth: usize) -> PResult<Tree> {
        self.note(SourceRole::Primary);
        let t = self.here();
        match t.text {
            "(" => {
                self.pos += 1;
                let inner = self.expression(1, depth + 1)?;
                self.expect(")")?;
                Ok(inner)
            }
            s if digits(s) || (s == "-" && digits(self.peek(1).text)) => {
                Ok(Tree::new(t.span, "literal", self.integer()?.to_string()))
            }
            "not" | "-" => {
                self.pos += 1;
                let mut unary = Tree::new(t.span, "unary", t.text);
                unary.push(self.expression(if t.text == "not" { 3 } else { 7 }, depth + 1)?)?;
                Ok(unary)
            }
            s if s.starts_with(['\'', '"']) => {
                let value = serde_json::to_string(&self.string()?)
                    .map_err(|_| t.span.error("invalid string"))?;
                Ok(Tree::new(t.span, "literal", value))
            }
            "true" | "false" | "null" => {
                self.pos += 1;
                Ok(Tree::new(t.span, "literal", t.text))
            }
            _ => {
                let name = self.name()?;
                if name == "event" && self.eat(".") {
                    Ok(Tree::new(t.span, "var", format!("event.{}", self.ident()?)))
                } else if self.text() == "(" {
                    let positional = builtin(&name);
                    let mut call = Tree::new(t.span, "call", name);
                    self.arguments(&mut call, positional, depth)?;
                    Ok(call)
                } else if name.contains('.') {
                    Err(t.span.error("expected a qualified call"))
                } else {
                    Ok(Tree::new(t.span, "var", name))
                }
            }
        }
    }

    fn selectors(&mut self, mut lhs: Tree, depth: usize) -> PResult<Tree> {
        while self.eat(":") {
            let component = self.here().span;
            let mut name = self.reference(SourceRole::Component)?;
            if self.text() == "{" {
                let mut path = Tree::new(component, "component", name);
                path.push(lhs)?;
                return Ok(path);
            }
            self.expect(".")?;
            let member = self.here().span;
            name.push('.');
            name.push_str(self.ident()?);
            let method = self.text() == "(";
            let mut access = Tree::new(member, if method { "method" } else { "field" }, name);
            access.push(lhs)?;
            if method {
                self.arguments(&mut access, true, depth)?;
            }
            lhs = access;
        }
        if self.text() == "." {
            return Err(self
                .here()
                .span
                .error("component access requires entity:Component.member"));
        }
        Ok(lhs)
    }

    fn expression(&mut self, minimum: u8, depth: usize) -> PResult<Tree> {
        if depth > MAX_DEPTH {
            return Err(self.here().span.error("source nesting limit exceeded"));
        }
        let primary = self.primary(depth)?;
        let mut lhs = self.selectors(primary, depth)?;
        let mut compared = false;
        loop {
            let op = self.here();
            let prec = precedence(op.text);
            if prec < minimum {
                return Ok(lhs);
            }
            self.pos += 1;
            if prec == 4 && compared {
                return Err(op.span.error("chained comparison"));
            }
            compared |= prec == 4;
            let mut tree = match op.text {
                "has" => Tree::new(op.span, "has", self.reference(SourceRole::Component)?),
                "lacks" => Tree::new(op.span, "lacks", self.reference(SourceRole::Component)?),
                _ => Tree::new(op.span, "binary", op.text),
            };
            tree.push(lhs)?;
            if tree.expr.kind == "binary" {
                tree.push(self.expression(prec + 1, depth + 1)?)?;
            }
            lhs = tree;
        }
    }

    pub(super) fn atom(&mut self) -> PResult<Expr> {
        let primary = self.primary(0)?;
        let atom = self.selectors(primary, 0)?.expr;
        self.note(SourceRole::TargetEnd);
        Ok(atom)
    }

    pub(super) fn expr(&mut self) -> PResult<Expr> {
        Ok(self.expression(1, 0)?.expr)
    }

    pub(super) fn record(&mut self) -> PResult<Node> {
        self.note(SourceRole::Record);
        self.expect("{")?;
        let mut fields = Object::new();
        self.items("}", |p, t| {
            p.note(SourceRole::RecordKey);
            let key = p.ident()?;
            if fields.contains_key(key) {
                return Err(t.span.error(format!("duplicate field {key}")));
            }
            let value = if p.eat(":") {
                p.expr()?
            } else {
                Tree::new(t.span, "var", key).expr
            };
            fields.insert(key.to_owned(), Node::Expr(value));
            Ok(())
        })?;
        Ok(Node::Object(fields))
    }
}
