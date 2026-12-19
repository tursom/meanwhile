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
    fn arguments(&mut self, call: &mut Tree, depth: usize) -> PResult<()> {
        self.note(SourceRole::Arguments);
        self.expect("(")?;
        self.items(")", |p, t| {
            // A colon can still start a component selector: f(x:C.field).
            if is_ident(t.text) && p.peek(1).text == ":" && !matches!(p.peek(3).text, "." | "::") {
                return Err(t
                    .span
                    .error("expected positional arguments in declaration order"));
            }
            call.push(p.expression(1, depth + 1)?)
        })
    }

    fn primary(&mut self, depth: usize) -> PResult<Tree> {
        self.note(SourceRole::Primary);
        let t = self.here();
        match t.text {
            "match" => self.match_expression(depth),
            "exists" => self.exists_expression(depth),
            "(" => {
                self.pos += 1;
                let inner = self.expression(1, depth + 1)?;
                self.expect(")")?;
                Ok(inner)
            }
            s if digits(s) || (s == "-" && digits(self.peek(1).text)) => {
                Ok(Tree::new(t.span, "literal", self.integer()?.to_string()))
            }
            _ if t.kind == crate::mw::TokenKind::Float => {
                Ok(Tree::new(t.span, "literal", self.literal(0)?.to_string()))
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
                    let mut call = Tree::new(t.span, "call", name);
                    self.arguments(&mut call, depth)?;
                    Ok(call)
                } else if name
                    .strip_prefix("std.math.")
                    .is_some_and(crate::math_constant)
                {
                    Ok(Tree::new(t.span, "call", name))
                } else if name.contains('.') {
                    Err(t.span.error("expected a qualified call"))
                } else {
                    Ok(Tree::new(t.span, "var", name))
                }
            }
        }
    }

    fn selectors(&mut self, mut lhs: Tree, depth: usize) -> PResult<Tree> {
        loop {
            if self.text() == "." && matches!(self.peek(1).text, "source" | "target") {
                self.pos += 1;
                let endpoint = self.here();
                self.pos += 1;
                self.expect("(")?;
                self.expect(")")?;
                let mut access = Tree::new(endpoint.span, "endpoint", endpoint.text);
                access.push(lhs)?;
                lhs = access;
                continue;
            }
            if !self.eat(":") {
                break;
            }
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
                self.arguments(&mut access, depth)?;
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

    // Keep the subject and each arm exactly once. A pattern without literals
    // denotes `_`; a conditions arm carries a bool expression in its place.
    fn match_expression(&mut self, depth: usize) -> PResult<Tree> {
        let span = self.here().span;
        self.pos += 1;
        let subject = self.text() != "{";
        let mut tree = Tree::new(span, if subject { "match" } else { "conditions" }, "");
        if subject {
            tree.push(self.expression(1, depth + 1)?)?;
        }
        self.expect("{")?;
        let mut fallback = false;
        let mut seen = BTreeSet::new();
        self.items("}", |p, token| {
            if fallback {
                return Err(token.span.error("match wildcard must be last"));
            }
            let mut test = Tree::new(token.span, "pattern", "");
            if p.eat("_") {
                fallback = true;
            } else if subject {
                loop {
                    let start = p.here();
                    let literal = p.literal(0)?;
                    if literal.is_array() {
                        return Err(start.span.error("expected scalar match pattern"));
                    }
                    let text = literal.to_string();
                    if !seen.insert(text.clone()) {
                        return Err(start.span.error("duplicate match pattern"));
                    }
                    test.push(Tree::new(start.span, "literal", text))?;
                    if !p.eat("|") {
                        break;
                    }
                }
            } else {
                test = p.expression(1, depth + 1)?;
            }
            tree.push(test)?;
            p.expect("=>")?;
            tree.push(p.expression(1, depth + 1)?)
        })?;
        if tree.expr.args.len() < 2 || !subject && !fallback {
            return Err(span.error("match requires arms and condition matches require a final _"));
        }
        Ok(tree)
    }

    fn exists_expression(&mut self, depth: usize) -> PResult<Tree> {
        let span = self.here().span;
        self.pos += 1;
        let start = self.expression(1, depth + 1)?;
        self.expect("-[")?;
        let binding = if self.text() == ":" {
            ""
        } else {
            self.ident()?
        };
        if super::declarations::reserved(binding) {
            return Err(span.error("reserved edge binding"));
        }
        self.expect(":")?;
        let mut tree = Tree::new(span, "exists", self.reference(SourceRole::Component)?);
        self.expect("]->")?;
        tree.push(start)?;
        tree.push(self.expression(5, depth + 1)?)?;
        let mut filter = if self.eat("where") {
            self.note(SourceRole::EdgeFilter);
            self.expression(1, depth + 1)?
        } else {
            Tree::new(span, "literal", "true")
        };
        // Bind only references in the filter, never either endpoint.
        let mut pending = vec![&mut filter.expr];
        while let Some(e) = pending.pop() {
            if e.kind == "exists" {
                return Err(e.span.error("nested exists filters are unsupported"));
            }
            if e.kind == "var" && e.name == binding {
                e.kind = "candidate";
            }
            pending.extend(&mut e.args);
        }
        tree.push(filter)?;
        Ok(tree)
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
