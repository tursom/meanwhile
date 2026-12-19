use super::*;

fn section(kind: &str) -> Option<&'static str> {
    Some(match kind {
        "enum" | "open" => "enums",
        "extend" => "extend_enums",
        "component" => "components",
        "facet" => "scope_facets",
        "index" => "indexes",
        "fn" => "predicates",
        "native" => "natives",
        "hook" => "extension_points",
        "event" => "occurrences",
        "query" => "queries",
        "view" => "views",
        "action" => "actions",
        "on" => "reactions",
        _ => return None,
    })
}

pub(super) fn reserved(name: &str) -> bool {
    name.starts_with("__mw_")
        || matches!(
            name,
            "true"
                | "false"
                | "null"
                | "and"
                | "or"
                | "not"
                | "match"
                | "exists"
                | "self"
                | "node"
                | "edge"
                | "event"
                | "acc"
        )
}

fn params_node(params: &[(String, String)]) -> Node {
    plain(Value::Object(
        params
            .iter()
            .map(|(k, ty)| (k.clone(), Value::String(ty.clone())))
            .collect(),
    ))
}

impl Parser<'_, '_> {
    fn params(&mut self, event: bool) -> PResult<Vec<(String, String)>> {
        self.expect("(")?;
        let mut seen = BTreeSet::new();
        let mut params = Vec::new();
        self.items(")", |p, t| {
            p.note(SourceRole::Parameter);
            let name = p.ident()?;
            if !seen.insert(name) || (!event && reserved(name)) {
                return Err(t
                    .span
                    .error(format!("duplicate or reserved parameter {name}")));
            }
            p.expect(":")?;
            params.push((name.to_owned(), p.type_name()?));
            Ok(())
        })?;
        Ok(params)
    }

    fn fields(&mut self, owner: &str) -> PResult<Map<String, Value>> {
        self.note(SourceRole::Body);
        self.expect("{")?;
        let mut fields = Map::new();
        self.items("}", |p, t| {
            p.note(SourceRole::Field);
            let field = p.ident()?;
            p.mark(format!("{owner}.fields.{field}"), t.span)?;
            p.expect(":")?;
            let mut schema = json!({"type": p.type_name()?});
            for bound in ["min", "max"] {
                if p.eat(bound) {
                    schema[bound] = p.integer()?.into();
                }
            }
            if p.eat("=") {
                let start = p.here().span;
                schema["default"] = p.literal(0)?;
                if schema["type"] == "int" && schema["default"].is_f64() {
                    return Err(start.error("expected integer default"));
                }
            }
            p.note(SourceRole::FieldEnd);
            fields.insert(field.to_owned(), schema);
            Ok(())
        })?;
        Ok(fields)
    }

    fn component(&mut self, name: &str) -> PResult<Object> {
        self.expect("on")?;
        if !matches!(self.text(), "node" | "edge" | "any") {
            return Err(self.here().span.error("expected node, edge or any"));
        }
        let mut spec = object([("target", plain(self.ident()?))]);
        if self.eat("indexed") {
            spec.insert("edge_index".into(), plain(true));
        }
        if self.eat("requires") {
            let mut requires = vec![self.reference(SourceRole::Component)?];
            while self.eat(",") && self.text() != "{" {
                requires.push(self.reference(SourceRole::Component)?);
            }
            spec.insert("requires".into(), plain(requires));
        }
        let fields = self.fields(&format!("components.{name}"))?;
        if !fields.is_empty() {
            spec.insert("fields".into(), plain(fields));
        }
        Ok(spec)
    }

    fn enumeration(&mut self, span: Span, open: bool) -> PResult<Object> {
        self.note(SourceRole::Body);
        self.expect("{")?;
        let mut values = Vec::new();
        self.items("}", |p, _| {
            values.push(p.string()?);
            Ok(())
        })?;
        if values.is_empty() {
            return Err(span.error("empty enum"));
        }
        let mut spec = object([("values", plain(values))]);
        if open {
            spec.insert("open".into(), plain(true));
        }
        Ok(spec)
    }

    fn index(&mut self, span: Span) -> PResult<Object> {
        self.expect("on")?;
        let mut spec = object([("target", plain(self.reference(SourceRole::Component)?))]);
        if self.eat("where") {
            spec.insert("where".into(), Node::Expr(self.expr()?));
        }
        self.expect("order")?;
        self.expect("by")?;
        self.expect("(")?;
        let mut order = Vec::new();
        self.items(")", |p, _| {
            p.note(SourceRole::OrderField);
            order.push(p.ident()?);
            Ok(())
        })?;
        if order.is_empty() {
            return Err(span.error("empty index order"));
        }
        spec.insert("order_by".into(), plain(order));
        Ok(spec)
    }

    fn action(&mut self, params: &[(String, String)]) -> PResult<Object> {
        self.expect("requires")?;
        if !matches!(
            self.text(),
            "read" | "write" | "author" | "approve" | "export" | "system_sync"
        ) {
            return Err(self.here().span.error("unknown action permission"));
        }
        let permission = self.ident()?;
        let shadows = params
            .iter()
            .any(|(name, _)| matches!(name.as_str(), "start" | "end" | "checkpoint"));
        self.note(SourceRole::Body);
        self.expect("{")?;
        let (guards, body) = self.action_body(shadows)?;
        let mut spec = object([
            ("params", params_node(params)),
            ("required_perm", plain(permission)),
            ("body", Node::Body(body)),
        ]);
        if !guards.is_empty() {
            spec.insert("guards".into(), Node::List(guards));
        }
        Ok(spec)
    }

    fn reaction(&mut self, span: Span) -> PResult<()> {
        let name = self.reactions.to_string();
        self.mark(format!("reactions.{name}"), span)?;
        let mut spec = object([("on", plain(self.reference(SourceRole::Event)?))]);
        if self.eat("when") {
            spec.insert("where".into(), Node::Expr(self.expr()?));
        }
        self.note(SourceRole::Body);
        self.expect("{")?;
        spec.insert("body".into(), Node::Body(self.body(false)?));
        self.parsed.declarations.push(Declaration {
            section: "reactions".into(),
            name,
            spec,
        });
        self.reactions += 1;
        Ok(())
    }

    fn declaration(&mut self) -> PResult<()> {
        let span = self.here().span;
        let kind = self.ident()?;
        if kind == "on" {
            return self.reaction(span);
        }
        if matches!(kind, "predicate" | "capability" | "property") {
            return Err(span.error(format!(
                "{kind} was removed; use fn with an explicit return type"
            )));
        }
        let section =
            section(kind).ok_or_else(|| span.error(format!("unknown declaration {kind}")))?;
        if matches!(kind, "open" | "extend") {
            self.expect("enum")?;
        }
        if kind == "native" {
            self.expect("fn")?;
        }
        let name = if kind == "extend" {
            self.reference(SourceRole::Type)?
        } else {
            self.ident()?.to_owned()
        };
        let mut owner = None;
        let mut params = Vec::new();
        let spec = match kind {
            "component" => self.component(&name)?,
            "facet" => {
                if !matches!(self.text(), "privileged" | "ordinary") {
                    return Err(self
                        .here()
                        .span
                        .error("facet requires privileged or ordinary"));
                }
                object([
                    ("privileged", plain(self.ident()? == "privileged")),
                    ("fields", plain(self.fields(&format!("{section}.{name}"))?)),
                ])
            }
            "enum" | "open" | "extend" => self.enumeration(span, kind == "open")?,
            "index" => self.index(span)?,
            "event" => object([("fields", params_node(&self.params(true)?))]),
            "native" => {
                let types = self
                    .params(false)?
                    .into_iter()
                    .map(|(_, ty)| ty)
                    .collect::<Vec<_>>();
                self.expect("->")?;
                object([
                    ("params", plain(types)),
                    ("returns", plain(self.type_name()?)),
                ])
            }
            "hook" => {
                let params = self.params(false)?;
                self.expect("->")?;
                let returns = self.type_name()?;
                self.expect("reduce")?;
                object([
                    ("params", params_node(&params)),
                    ("returns", plain(returns)),
                    ("reducer", plain(self.ident()?)),
                ])
            }
            "query" | "view" => object([
                ("params", params_node(&self.params(false)?)),
                ("body", Node::Body(self.query()?)),
            ]),
            "fn" | "action" => {
                params = self.params(false)?;
                if self.eat("on") {
                    self.note(SourceRole::Owner);
                    if matches!(self.text(), "node" | "edge" | "ref") {
                        return Err(self
                            .here()
                            .span
                            .error("expected a component, not a base type"));
                    }
                    owner = Some(self.ident()?);
                }
                if kind == "action" {
                    self.action(&params)?
                } else {
                    if owner.is_none()
                        && (reserved(&name)
                            || builtin(&name)
                            || matches!(name.as_str(), "get" | "has" | "choose"))
                    {
                        return Err(span.error(format!("reserved function name {name}")));
                    }
                    self.expect("->")?;
                    let returns = self.type_name()?;
                    self.note(SourceRole::Body);
                    self.expect("{")?;
                    self.expect("return")?;
                    let expr = self.expr()?;
                    self.expect("}")?;
                    object([("returns", plain(returns)), ("expr", Node::Expr(expr))])
                }
            }
            _ => return Err(span.error(format!("unknown declaration {kind}"))),
        };
        let path = match owner {
            Some(component) => format!("members.{component}.{name}"),
            None => format!("{section}.{name}"),
        };
        self.mark(path, span)?;
        if kind == "fn" || owner.is_some() {
            // Use the same ordered signature IR for all functions. An empty
            // component denotes an ordinary fn and never binds a receiver.
            self.parsed.members.push(Member {
                span,
                kind: kind.into(),
                component: owner.unwrap_or_default().into(),
                name,
                params,
                spec,
            });
        } else {
            self.parsed.declarations.push(Declaration {
                section: section.into(),
                name,
                spec,
            });
        }
        Ok(())
    }

    fn header(&mut self) -> PResult<(String, u32)> {
        let package = self.here().span;
        let id = self.path()?;
        if !id.is_ascii() {
            return Err(package.error("package names must be ASCII"));
        }
        self.expect("@")?;
        Ok((id, self.count()?))
    }

    fn dependency(&mut self, seen: &mut BTreeSet<String>, deps: &mut Vec<Value>) -> PResult<()> {
        let span = self.here().span;
        let (id, version) = self.header()?;
        if !seen.insert(id.clone()) {
            return Err(span.error(format!("duplicate dependency {id}")));
        }
        self.mark(format!("requires.{}", deps.len()), span)?;
        deps.push(json!({"id": id, "version": version}));
        Ok(())
    }

    pub(super) fn document(mut self, mut errors: Option<&mut Vec<Diagnostic>>) -> PResult<Parsed> {
        self.begin_item();
        match self.expect("pack").and_then(|_| self.header()) {
            Ok((id, version)) => {
                self.parsed.header["pack"] = json!({"id": id, "version": version});
                self.end_item(true);
            }
            Err(e) => self.synchronize(0, e, errors.as_deref_mut())?,
        }
        let mut seen = BTreeSet::new();
        let mut deps = Vec::new();
        let mut imports = true;
        while !self.text().is_empty() {
            self.begin_item();
            let start = self.pos;
            let result = if imports && self.eat("use") {
                self.dependency(&mut seen, &mut deps)
            } else {
                imports = false;
                self.declaration()
            };
            match result {
                Ok(()) => {
                    self.end_item(true);
                    self.parsed
                        .locations
                        .extend(std::mem::take(&mut self.pending));
                }
                Err(e) => self.synchronize(start + 1, e, errors.as_deref_mut())?,
            }
        }
        if !deps.is_empty() {
            self.parsed.header["requires"] = Value::Array(deps);
        }
        Ok(self.parsed)
    }

    fn synchronize(
        &mut self,
        resume: usize,
        error: Diagnostic,
        errors: Option<&mut Vec<Diagnostic>>,
    ) -> PResult<()> {
        let Some(errors) = errors else {
            return Err(error);
        };
        self.end_item(false);
        if errors.len() + 1 >= MAX_DIAGNOSTICS {
            return Err(error);
        }
        errors.push(error);
        self.pending.clear();
        // Skip a damaged body, but allow a declaration on a new line to
        // resynchronize even when the closing brace is still being typed.
        let failed_at = self.pos;
        self.pos = resume;
        let mut braces = 0usize;
        let mut line = 0;
        while !self.text().is_empty() {
            let t = self.here();
            // In a source snapshot a dangling comma can make the parser
            // consume the next declaration keyword as a field or expression.
            // Reconsider that one token only, not the entire damaged body.
            let consumed_keyword = self.source_items.is_some()
                && self.pos + 1 == failed_at
                && t.span.line > line
                && is_ident(self.peek(1).text);
            if (self.pos >= failed_at || consumed_keyword)
                && (braces == 0 || t.span.line > line)
                && (section(t.text).is_some() || t.text == "use")
                && !(t.text == "event" && self.peek(1).text == ".")
            {
                break;
            }
            line = t.span.line;
            match t.text {
                "{" => braces += 1,
                "}" => braces = braces.saturating_sub(1),
                _ => {}
            }
            self.pos += 1;
        }
        self.end_item(false);
        Ok(())
    }
}
