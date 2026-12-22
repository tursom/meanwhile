use super::*;

struct Block {
    outer: Body,
    span: Span,
    statement: Object,
    mark: usize,
    // Loops have a single body; matches resume pattern parsing after each arm.
    patterns: Option<expr::Patterns>,
    arms: Vec<(Expr, Body)>,
}

impl<'a> Parser<'_, 'a> {
    /// Preserve the original guards vector until the first reasoned guard.
    /// After it, even plain guards must stay in the body to retain source order.
    pub(super) fn action_body(&mut self, shadows_step: bool) -> PResult<(Vec<Node>, Body)> {
        let mut guards = Vec::new();
        let mut prefix = Vec::new();
        while self.text() == "guard" {
            let span = self.here().span;
            self.pos += 1;
            let expr = Node::Expr(self.expr()?);
            if self.eat("else") {
                let reason = plain(self.string()?);
                prefix.push((
                    span,
                    object([("op", plain("require")), ("expr", expr), ("reason", reason)]),
                ));
            } else if prefix.is_empty() {
                guards.push(expr);
            } else {
                prefix.push((span, object([("op", plain("guard")), ("expr", expr)])));
            }
        }
        prefix.extend(self.body(shadows_step)?);
        Ok((guards, prefix))
    }

    /// After the opening brace and any leading action guards. Park enclosing
    /// blocks on the heap so expression parsing has the same stack at any depth.
    pub(super) fn body(&mut self, shadows_step: bool) -> PResult<Body> {
        let mut blocks: Vec<Block> = Vec::new();
        let mut locals = Vec::new();
        let mut body = Vec::new();
        loop {
            if self.eat("}") {
                let Some(mut block) = blocks.pop() else {
                    return Ok(body);
                };
                for name in locals.drain(block.mark..) {
                    self.parameters.remove(&name);
                }
                if block.patterns.is_some() {
                    block.arms.last_mut().unwrap().1 = std::mem::take(&mut body);
                    if self.open_arm(&mut block, &mut locals)? {
                        blocks.push(block);
                        continue;
                    }
                    block
                        .statement
                        .insert("arms".into(), Node::Arms(block.arms));
                } else {
                    block.statement.insert("body".into(), Node::Body(body));
                }
                body = block.outer;
                body.push((block.span, block.statement));
                continue;
            }
            let t = self.here();
            self.note(SourceRole::Statement);
            let mark = locals.len();
            let (statement, patterns) = if t.text == "match" {
                let (subject, patterns) = self.match_head(0)?;
                let mut stmt = object([("op", plain("match"))]);
                if let Some(subject) = subject {
                    stmt.insert("subject".into(), Node::Expr(subject.expr));
                }
                (stmt, Some(patterns))
            } else {
                let stmt = self.statement(shadows_step)?;
                // Initializers and loop seeds cannot see the new slot.
                if let Some(Node::Json(Value::String(name))) =
                    stmt.get("bind").or_else(|| stmt.get("name"))
                {
                    if !self.parameters.insert(name.clone()) {
                        return Err(t.span.error(format!("duplicate binding {name}")));
                    }
                    locals.push(name.clone());
                }
                if !matches!(t.text, "step" | "for") {
                    body.push((t.span, stmt));
                    continue;
                }
                self.note(SourceRole::LoopBody);
                self.expect("{")?;
                (stmt, None)
            };
            if blocks.len() + 1 >= MAX_DEPTH {
                return Err(t.span.error("source nesting limit exceeded"));
            }
            let mut block = Block {
                outer: std::mem::take(&mut body),
                span: t.span,
                statement,
                mark,
                patterns,
                arms: Vec::new(),
            };
            if block.patterns.is_some() {
                self.open_arm(&mut block, &mut locals)?;
            }
            blocks.push(block);
        }
    }

    fn open_arm(&mut self, block: &mut Block, locals: &mut Vec<String>) -> PResult<bool> {
        let Some(test) = self.next_pattern(block.patterns.as_mut().unwrap(), 0)? else {
            return Ok(false);
        };
        self.expect("{")?;
        if let Some(name) = test.expr.binder() {
            self.parameters.insert(name.into());
            locals.push(name.into());
        }
        block.arms.push((test.expr, Vec::new()));
        Ok(true)
    }

    fn statement(&mut self, shadows_step: bool) -> PResult<Object> {
        let span = self.here().span;
        let op = self.ident()?;
        match op {
            "guard" => Err(span.error("guard must precede action statements; use check here")),
            "check" => Ok(object([
                ("op", plain("guard")),
                ("expr", Node::Expr(self.expr()?)),
            ])),
            "let" => {
                let name = self.binding_name()?;
                self.expect("=")?;
                Ok(object([
                    ("op", plain(op)),
                    ("name", name),
                    ("value", Node::Expr(self.expr()?)),
                ]))
            }
            "node" | "edge" => self.entity(op),
            "create" => Err(span.error("create was removed; use node name [id expr] { ... } or edge name from src to dst [id expr] { ... }")),
            "claim" => {
                let target = self.expr()?;
                self.expect("path")?;
                let path = self.path()?;
                Ok(object([
                    ("op", plain(op)),
                    ("target", Node::Expr(target)),
                    ("path", plain(path.split('.').collect::<Vec<_>>())),
                ]))
            }
            "call" => {
                let call = self.atom()?;
                if call.kind != "method" {
                    return Err(span.error("expected call entity:Component.Action(...)"));
                }
                Ok(object([("op", plain(op)), ("call", Node::Expr(call))]))
            }
            "set" | "patch" | "step" => self.update(op, span, shadows_step),
            "transfer" => self.transfer(),
            "emit" => Ok(object([
                ("op", plain(op)),
                ("occurrence", plain(self.reference(SourceRole::Event)?)),
                ("fields", self.record()?),
            ])),
            "deliver" => Ok(object([
                ("op", plain(op)),
                ("channel", plain(self.path()?)),
                ("fields", self.record()?),
            ])),
            "barrier" => {
                if !matches!(self.text(), "ready" | "must_complete") {
                    return Err(self.here().span.error("expected ready or must_complete"));
                }
                Ok(object([
                    ("op", plain(op)),
                    ("kind", plain(self.ident()?)),
                    ("reason", plain(self.ident()?)),
                    ("fields", self.record()?),
                ]))
            }
            "yield" => {
                self.expect("boundary")?;
                Ok(object([("op", plain("yield_boundary"))]))
            }
            "for" => self.for_each(),
            _ => Err(span.error(format!("unknown statement {op}; actions require call"))),
        }
    }

    fn binding_name(&mut self) -> PResult<Node> {
        self.local_name().map(plain)
    }

    pub(super) fn local_name(&mut self) -> PResult<&'a str> {
        let span = self.here().span;
        let name = self.ident()?;
        if declarations::reserved(name) || matches!(name, "start" | "end" | "checkpoint") {
            return Err(span.error(format!("reserved binding name {name}")));
        }
        Ok(name)
    }

    pub(super) fn entity(&mut self, kind: &str) -> PResult<Object> {
        let name = self.here();
        self.note(SourceRole::Entity);
        let bind = self.binding_name()?;
        let mut stmt = object([("op", plain(format!("create_{kind}"))), ("bind", bind)]);
        if kind == "edge" {
            self.expect("from")?;
            stmt.insert("from".into(), Node::Expr(self.expr()?));
            self.expect("to")?;
            stmt.insert("to".into(), Node::Expr(self.expr()?));
        }
        let id = if self.eat("id") {
            self.expr()?
        } else {
            Expr {
                span: name.span,
                kind: "literal",
                name: json!(name.text).to_string(),
                args: vec![],
            }
        };
        stmt.insert("id".into(), Node::Expr(id));
        self.note(SourceRole::EntityBody);
        self.expect("{")?;
        let mut components = Vec::new();
        let mut seen = BTreeSet::new();
        while !self.eat("}") {
            let span = self.here().span;
            let component = self.reference(SourceRole::Component)?;
            if !seen.insert(component.clone()) {
                return Err(span.error(format!("duplicate component {component} on {}", name.text)));
            }
            components.push((span, component, self.record()?));
        }
        if kind == "edge" && components.is_empty() {
            return Err(name.span.error("edge requires at least one component"));
        }
        stmt.insert("components".into(), Node::Components(components));
        Ok(stmt)
    }

    fn update(&mut self, op: &str, span: Span, shadows_step: bool) -> PResult<Object> {
        let mut path = self.atom()?;
        if op == "patch" {
            if path.kind != "component" {
                return Err(span.error("expected patch entity:Component { ... }"));
            }
            let target = path.args.into_iter().next().expect("component receiver");
            return Ok(object([
                ("op", plain(op)),
                ("target", Node::Expr(target)),
                ("component", plain(path.name)),
                ("fields", self.record()?),
            ]));
        }
        // 先剥离值投影，再拆最外层实体字段，避免把依赖包名中的点当成路径。
        let mut tail = Vec::new();
        while op == "set" && path.kind == "member" {
            tail.push(path.name);
            path = path.args.into_iter().next().expect("value receiver");
        }
        if path.kind != "field" {
            return Err(span.error("expected entity:Component.field"));
        }
        let (component, field) = path.name.rsplit_once('.').expect("field selector");
        let receiver = path.args.into_iter().next().expect("field receiver");
        if op == "set" {
            self.expect("=")?;
            let mut field = field.to_owned();
            for key in tail.into_iter().rev() {
                field.push('.');
                field.push_str(&key);
            }
            return Ok(object([
                ("op", plain("set_field")),
                ("target", Node::Expr(receiver)),
                ("component", plain(component)),
                ("field", plain(field)),
                ("value", Node::Expr(self.expr()?)),
            ]));
        }
        if shadows_step {
            return Err(
                span.error("step would shadow an action parameter: start, end or checkpoint")
            );
        }
        self.expect("to")?;
        let target = self.expr()?;
        self.expect("using")?;
        let mut step = object([
            ("op", plain("step_loop")),
            ("clock", Node::Expr(receiver)),
            ("component", plain(component)),
            ("field", plain(field)),
            ("target", Node::Expr(target)),
            ("index", plain(self.reference(SourceRole::Index)?)),
        ]);
        if self.eat("hook") {
            step.insert("hook".into(), plain(self.reference(SourceRole::Hook)?));
        }
        self.expect("limit")?;
        step.insert("max_steps".into(), plain(self.count()?));
        Ok(step)
    }

    fn transfer(&mut self) -> PResult<Object> {
        let amount = self.expr()?;
        self.expect("from")?;
        let src = self.expr()?;
        self.expect("to")?;
        let dest = self.expr()?;
        self.expect("field")?;
        let component = self.reference(SourceRole::Component)?;
        self.expect(".")?;
        Ok(object([
            ("op", plain("transfer")),
            ("amount", Node::Expr(amount)),
            ("from", Node::Expr(src)),
            ("to", Node::Expr(dest)),
            ("component", plain(component)),
            ("field", plain(self.ident()?)),
        ]))
    }

    fn for_each(&mut self) -> PResult<Object> {
        let edge = if self.eat("node") {
            None
        } else {
            Some(self.binding_name()?)
        };
        self.expect("in")?;
        let seed = self.expr()?;
        let direction = match self.text() {
            "->" => "outgoing",
            "<-" => "incoming",
            "<->" => "both",
            _ => return Err(self.here().span.error("expected ->, <- or <->")),
        };
        self.pos += 1;
        let component = self.reference(SourceRole::Component)?;
        if let Some(bind) = edge {
            self.expect("scan")?;
            let scan = self.count()?;
            self.expect("limit")?;
            return Ok(object([
                ("op", plain("for_each_edge")),
                ("bind", bind),
                ("seed", Node::Expr(seed)),
                ("direction", plain(direction)),
                ("component", plain(component)),
                ("scan", plain(scan)),
                ("limit", plain(self.count()?)),
            ]));
        }
        let mut graph = object([
            ("direction", plain(direction)),
            ("edge_filter", plain(json!({"primary_comp": component}))),
        ]);
        if self.eat("via") {
            self.note(SourceRole::EdgeFilter);
            graph.insert("edge_guard".into(), Node::Expr(self.expr()?));
        }
        if self.eat("where") {
            self.note(SourceRole::NodeFilter);
            graph.insert("node_filter".into(), Node::Expr(self.expr()?));
        }
        if self.eat("depth") {
            graph.insert("op".into(), plain("traverse"));
            graph.insert("max_depth".into(), plain(self.count()?));
        } else {
            self.expect("scan")?;
            graph.insert("op".into(), plain("neighbors"));
            graph.insert("limit".into(), plain(self.count()?));
        }
        self.expect("limit")?;
        Ok(object([
            ("op", plain("for_each")),
            ("seed", Node::Expr(seed)),
            ("graph", Node::Object(graph)),
            ("limit", plain(self.count()?)),
        ]))
    }

    pub(super) fn query(&mut self) -> PResult<Body> {
        self.note(SourceRole::Body);
        self.expect("{")?;
        let mut body = Vec::new();
        let t = self.here();
        if matches!(t.text, "first" | "scan") {
            self.pos += 1;
            let op = if t.text == "first" {
                "index_min"
            } else {
                "index_range"
            };
            let mut source = object([
                ("op", plain(op)),
                ("index", plain(self.reference(SourceRole::Index)?)),
            ]);
            if self.eat("prefix") {
                self.expect("(")?;
                let mut prefix = Vec::new();
                self.items(")", |p, _| {
                    prefix.push(Node::Expr(p.expr()?));
                    Ok(())
                })?;
                if prefix.is_empty() {
                    return Err(t.span.error("empty prefix"));
                }
                source.insert("prefix".into(), Node::List(prefix));
            }
            for key in ["gt", "lte"] {
                if self.eat(key) {
                    source.insert(key.into(), Node::Expr(self.expr()?));
                }
            }
            if t.text == "scan" {
                self.expect("limit")?;
                source.insert("limit".into(), plain(self.count()?));
            }
            body.push((t.span, source));
        }
        let project_span = self.here().span;
        self.note(SourceRole::Project);
        self.expect("project")?;
        let mut project = object([("op", plain("project"))]);
        if self.eat("where") {
            project.insert("where".into(), Node::Expr(self.expr()?));
        }
        project.insert("fields".into(), self.record()?);
        body.push((project_span, project));
        self.expect("}")?;
        Ok(body)
    }
}
