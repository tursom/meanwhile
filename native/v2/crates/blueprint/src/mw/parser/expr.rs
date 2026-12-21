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
                    "literal" | "enum" | "var" | "candidate" | "item" | "call" => 0,
                    "binary" => 2,
                    "collect" | "exists" => 3,
                    _ => 1,
                }),
            },
            height: 0,
        }
    }

    fn symbol(span: Span, ty: &str, member: &str) -> Self {
        Self::new(span, "enum", format!("{ty}.{member}"))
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

impl<'a> Parser<'_, 'a> {
    fn arguments(&mut self, call: &mut Tree, depth: usize) -> PResult<()> {
        self.note(SourceRole::Arguments);
        self.expect("(")?;
        self.items(")", |p, t| {
            // A colon can still start a component selector: f(x:C.field).
            if is_ident(t.text)
                && p.peek(1).text == ":"
                && !matches!(p.peek(3).text, "." | "::" | "<")
            {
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
            "{" | "[" => {
                self.pos += 1;
                let record = t.text == "{";
                let mut value = Tree::new(t.span, if record { "record" } else { "list" }, "");
                let mut keys = BTreeSet::new();
                self.items(if record { "}" } else { "]" }, |p, token| {
                    if record {
                        let quoted = token.text.starts_with(['\'', '"']);
                        let key = if quoted {
                            p.string()?
                        } else {
                            p.ident()?.to_owned()
                        };
                        if !keys.insert(key.clone()) {
                            return Err(token.span.error(format!("duplicate field {key}")));
                        }
                        value.push(Tree::new(token.span, "literal", json!(key).to_string()))?;
                        if quoted {
                            p.expect(":")?;
                        } else if !p.eat(":") {
                            return value.push(Tree::new(token.span, "var", key));
                        }
                    }
                    value.push(p.expression(1, depth + 1)?)
                })?;
                Ok(value)
            }
            "match" => self.match_expression(depth),
            // Keep ordinary names and calls such as count() contextual.
            "exists" | "count" | "forall" | "sum" | "min" | "max"
                if is_ident(self.peek(1).text) && matches!(self.peek(2).text, "has" | "in") =>
            {
                self.collection_expression(depth)
            }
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
                Ok(Tree::new(t.span, "literal", self.literal()?.to_string()))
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
                if let Some((ty, member)) = self.enum_symbol()? {
                    if self.parameters.contains(&ty) {
                        let mut access = Tree::new(t.span, "member", member);
                        access.push(Tree::new(t.span, "var", ty))?;
                        return Ok(access);
                    }
                    return Ok(Tree::symbol(t.span, &ty, member));
                }
                let mut name = self.name()?;
                if self.generic_call() {
                    name = self.specialization_at(&name, 0, false)?;
                }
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
                    let kind = match self.expr_context {
                        ExprContext::EdgeFilter(binding) if name == binding => "candidate",
                        ExprContext::CollectionItem(binding) if name == binding => "item",
                        _ => "var",
                    };
                    Ok(Tree::new(t.span, kind, name))
                }
            }
        }
    }

    fn selectors(&mut self, mut lhs: Tree, depth: usize) -> PResult<Tree> {
        loop {
            if self.eat("[") {
                let mut access = Tree::new(self.here().span, "key", "");
                access.push(lhs)?;
                access.push(self.expression(1, depth + 1)?)?;
                self.expect("]")?;
                lhs = access;
                continue;
            }
            if self.text() == "."
                && matches!(self.peek(1).text, "source" | "target")
                && self.peek(2).text == "("
            {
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
            if self.text() == "."
                && matches!(
                    lhs.expr.kind,
                    "field" | "member" | "key" | "enum" | "call" | "var"
                )
                && self.peek(2).text != "("
            {
                self.pos += 1;
                let mut access = Tree::new(self.here().span, "member", self.ident()?);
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
                    if start.text == "[" {
                        return Err(start.span.error("expected scalar match pattern"));
                    }
                    let literal = if let Some((ty, member)) = p.enum_symbol()? {
                        Tree::symbol(start.span, &ty, member)
                    } else {
                        Tree::new(start.span, "literal", p.literal()?.to_string())
                    };
                    if !seen.insert(literal.expr.name.clone()) {
                        return Err(start.span.error("duplicate match pattern"));
                    }
                    test.push(literal)?;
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

    // Restore the outer context even when recovering from a broken declaration.
    fn scoped_expression(
        &mut self,
        context: ExprContext<'a>,
        minimum: u8,
        depth: usize,
    ) -> PResult<Tree> {
        let outer = std::mem::replace(&mut self.expr_context, context);
        let result = self.expression(minimum, depth);
        self.expr_context = outer;
        result
    }

    pub(super) fn index_filter(&mut self) -> PResult<Expr> {
        Ok(self.scoped_expression(ExprContext::IndexFilter, 1, 0)?.expr)
    }

    fn check_collection_context(&self) -> PResult<()> {
        let message = match self.expr_context {
            ExprContext::Ordinary => return Ok(()),
            ExprContext::IndexFilter => "collection reads are forbidden in index filters",
            _ => "nested collection expressions are unsupported",
        };
        Err(self.here().span.error(message))
    }

    fn collection_expression(&mut self, depth: usize) -> PResult<Tree> {
        self.check_collection_context()?;
        let op = self.here();
        self.pos += 1;
        let span = self.here().span;
        let binding = self.ident()?;
        if super::declarations::reserved(binding) {
            return Err(span.error("reserved collection binding"));
        }
        let (direction, seed) = if self.eat("has") {
            ("nodes", Tree::new(span, "literal", "true"))
        } else {
            self.expect("in")?;
            let seed = self.scoped_expression(ExprContext::CollectionSource, 1, depth + 1)?;
            let direction = match self.text() {
                "->" => "out",
                "<-" => "in",
                "<->" => "both",
                _ => return Err(self.here().span.error("expected ->, <- or <->")),
            };
            self.pos += 1;
            (direction, seed)
        };
        let mut source = Tree::new(
            self.here().span,
            direction,
            self.reference(SourceRole::Component)?,
        );
        source.push(seed)?;
        let mut tree = Tree::new(op.span, "collect", op.text);
        tree.push(source)?;
        let context = ExprContext::CollectionItem(binding);
        tree.push(if self.eat("where") {
            // Unlike a graph operator's NodeFilter this inherits the outer frame.
            self.scoped_expression(context, 1, depth + 1)?
        } else {
            Tree::new(span, "literal", "true")
        })?;
        // For exists/count a following brace belongs to the enclosing production
        // (e.g. `project where exists x has C { ... }`), not to a projection.
        tree.push(if matches!(op.text, "exists" | "count") {
            Tree::new(span, "literal", "true")
        } else {
            self.expect("{")?;
            let value = self.scoped_expression(context, 1, depth + 1)?;
            self.expect("}")?;
            value
        })?;
        Ok(tree)
    }

    fn exists_expression(&mut self, depth: usize) -> PResult<Tree> {
        self.check_collection_context()?;
        let span = self.here().span;
        self.pos += 1;
        let start = self.scoped_expression(ExprContext::CollectionSource, 1, depth + 1)?;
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
        tree.push(self.scoped_expression(ExprContext::CollectionSource, 5, depth + 1)?)?;
        let filter = if self.eat("where") {
            self.note(SourceRole::EdgeFilter);
            self.scoped_expression(ExprContext::EdgeFilter(binding), 1, depth + 1)?
        } else {
            Tree::new(span, "literal", "true")
        };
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
