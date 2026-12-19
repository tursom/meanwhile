use super::*;

impl Parser<'_, '_> {
    /// After the opening brace and any leading action guards. Park enclosing
    /// loops on the heap so expression parsing has the same stack at any depth.
    pub(super) fn body(&mut self, shadows_step: bool) -> PResult<Body> {
        let mut loops: Vec<(Body, Span, Object)> = Vec::new();
        let mut body = Vec::new();
        loop {
            if self.eat("}") {
                let Some((outer, span, mut statement)) = loops.pop() else {
                    return Ok(body);
                };
                statement.insert("body".into(), Node::Body(body));
                body = outer;
                body.push((span, statement));
                continue;
            }
            let t = self.here();
            self.note(SourceRole::Statement);
            let statement = self.statement(shadows_step)?;
            if matches!(t.text, "step" | "for") {
                if loops.len() + 1 >= MAX_DEPTH {
                    return Err(self.here().span.error("source nesting limit exceeded"));
                }
                self.note(SourceRole::LoopBody);
                self.expect("{")?;
                loops.push((std::mem::take(&mut body), t.span, statement));
            } else {
                body.push((t.span, statement));
            }
        }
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

    fn update(&mut self, op: &str, span: Span, shadows_step: bool) -> PResult<Object> {
        let path = self.atom()?;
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
        if path.kind != "field" {
            return Err(span.error("expected entity:Component.field"));
        }
        let (component, field) = path.name.rsplit_once('.').expect("field selector");
        let receiver = path.args.into_iter().next().expect("field receiver");
        if op == "set" {
            self.expect("=")?;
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
        self.expect("node")?;
        self.expect("in")?;
        let seed = self.expr()?;
        let direction = match self.text() {
            "->" => "outgoing",
            "<-" => "incoming",
            "<->" => "both",
            _ => return Err(self.here().span.error("expected ->, <- or <->")),
        };
        self.pos += 1;
        let mut graph = object([
            ("direction", plain(direction)),
            (
                "edge_filter",
                plain(json!({"primary_comp": self.reference(SourceRole::Component)?})),
            ),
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
