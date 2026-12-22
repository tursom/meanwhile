use super::*;

fn section(kind: &str) -> Option<&'static str> {
    Some(match kind {
        "guide" => "guide",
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
        "action" | "node" | "edge" => "actions",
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
        self.parameters = params.iter().map(|(key, _)| key.clone()).collect();
        Ok(params)
    }

    // 局部类型使用独立的路径空间，既不占父组件字段，也不创建实体组件。
    // 此处不查找类型，交给包绑定阶段处理前向引用和同名遮蔽。
    fn local_value(&mut self, owner: &str, name: &str, span: Span, depth: usize) -> PResult<()> {
        let parent = owner.split_once('.').unwrap().1;
        let path = format!("{parent}::{name}");
        if depth >= 32 || path.len() > 128 {
            return Err(span.error("local component nesting or name limit exceeded"));
        }
        self.mark_declaration("value_types", &path, span)?;
        let spec = self.fields(&format!("value_types.{path}"), depth + 1)?;
        self.unit.parsed.declarations.push(Declaration {
            section: "value_types".into(),
            name: path,
            spec,
        });
        Ok(())
    }

    pub(super) fn fields(&mut self, owner: &str, depth: usize) -> PResult<Object> {
        self.note(SourceRole::Body);
        self.expect("{")?;
        let mut fields = Map::new();
        let mut checks = Object::new();
        let local = !owner.starts_with("scope_facets.");
        while !self.eat("}") {
            let t = self.here();
            // check 是上下文关键字。保留 check: bool；字段收齐后才解析规则，
            // 使 sale.cents 按当前声明的字段投影解析，而不是枚举符号。
            if local && self.peek(1).text != ":" && self.eat("check") {
                let name = self.ident()?;
                self.mark(format!("{owner}.checks.{name}"), t.span)?;
                self.expect(":")?;
                if checks.is_empty() {
                    self.parameters = fields.keys().cloned().collect();
                }
                checks.insert(name.to_owned(), Node::Expr(self.expr()?));
                self.eat(",");
                continue;
            }
            if !checks.is_empty() {
                return Err(t
                    .span
                    .error("fields and local components must precede checks"));
            }
            if local && self.peek(1).text != ":" && self.eat("component") {
                let name = self.ident()?;
                if reserved(name) || self.type_arg(name).is_some() {
                    return Err(t.span.error("reserved local component name"));
                }
                self.local_value(owner, name, t.span, depth)?;
                self.eat(",");
                continue;
            }
            self.note(SourceRole::Field);
            let field = self.ident()?;
            self.mark(format!("{owner}.fields.{field}"), t.span)?;
            self.expect(":")?;
            let ty = if local && self.peek(1).text == "{" && self.eat("component") {
                let name = format!("__mw_field_{field}");
                self.local_value(owner, &name, t.span, depth)?;
                self.note(SourceRole::TypeEnd);
                name
            } else {
                self.field_scope = owner.split_once('.').map(|(_, name)| name.to_owned());
                let ty = self.type_name();
                self.field_scope = None;
                ty?
            };
            let mut schema = json!({"type": ty});
            if self.eat("=") {
                let start = self.here().span;
                schema["default"] = self.default_value(&ty, 0)?;
                if ty == "int" && schema["default"].is_f64() {
                    return Err(start.error("expected integer default"));
                }
            }
            self.note(SourceRole::FieldEnd);
            fields.insert(field.to_owned(), schema);
            if !self.eat("}") {
                self.expect(",")?;
            } else {
                break;
            }
        }
        self.parameters.clear();
        let mut spec = Object::new();
        if !fields.is_empty() || !owner.starts_with("components.") {
            spec.insert("fields".into(), plain(fields));
        }
        if !checks.is_empty() {
            spec.insert("checks".into(), Node::Object(checks));
        }
        Ok(spec)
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
        spec.extend(self.fields(&format!("components.{name}"), 0)?);
        Ok(spec)
    }

    fn enumeration(&mut self, span: Span, open: bool) -> PResult<Object> {
        self.note(SourceRole::Body);
        self.expect("{")?;
        let mut values = Vec::new();
        self.items("}", |p, t| {
            values.push(if is_ident(t.text) {
                p.ident()?.to_owned()
            } else {
                p.string()?
            });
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
            spec.insert("where".into(), Node::Expr(self.index_filter()?));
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

    fn guide_ref(&mut self, role: SourceRole) -> PResult<String> {
        let span = self.here().span;
        self.note(role);
        let mut name = self.name()?;
        if role == SourceRole::Component && self.text() == "<" {
            name = self.specialization_at(&name, 0, true)?;
        }
        // 说明中的 Owner.Local 只导航本包局部定义，不让其成为外部可引用的类型。
        if role == SourceRole::Component {
            while self.eat(".") {
                name.push_str("::");
                name.push_str(self.ident()?);
                if name.len() > 128 {
                    return Err(span.error("local guide path too long"));
                }
            }
        }
        if name.contains('.') {
            return Ok(name);
        }
        // Recovery may be running without a valid pack header. Bound the
        // amplification of a long package path repeated by many short names.
        let package = self.unit.parsed.header["pack"]["id"]
            .as_str()
            .unwrap_or_default();
        self.unit.qualifier_budget = self
            .unit
            .qualifier_budget
            .checked_sub(package.len() + 1)
            .ok_or_else(|| span.error("guide references exceed blueprint budget"))?;
        Ok(format!("{package}.{name}"))
    }

    fn guide_list(&mut self, view_path: Option<&str>) -> PResult<Node> {
        self.expect("[")?;
        let mut values = Vec::new();
        self.items("]", |p, t| {
            let value = if let Some(path) = view_path {
                p.mark(format!("{path}.{}", values.len()), t.span)?;
                p.guide_ref(SourceRole::View)?
            } else {
                p.string()?
            };
            values.push(value);
            Ok(())
        })?;
        Ok(plain(values))
    }

    fn focus_spec(&mut self, name: &str) -> PResult<Node> {
        if self.text() == "[" {
            return Err(self.here().span.error("expected scalar focus type"));
        }
        let ty = self.type_name()?;
        let mut spec = json!({"type": ty});
        if self.eat("default") {
            spec["default"] = self.default_value(&ty, 0)?;
        }
        if self.eat("from") {
            self.mark(format!("guide.focus.{name}.from_query"), self.here().span)?;
            spec["from_query"] = self.guide_ref(SourceRole::View)?.into();
        }
        Ok(plain(spec))
    }

    fn guide_map(&mut self, key: &str) -> PResult<Node> {
        self.expect("{")?;
        let mut entries = Object::new();
        self.items("}", |p, t| {
            let name = match key {
                "components" => p.guide_ref(SourceRole::Component)?,
                "focus" => {
                    p.note(SourceRole::Parameter);
                    let name = p.ident()?;
                    if reserved(name) {
                        return Err(t.span.error(format!("reserved focus variable {name}")));
                    }
                    name.to_owned()
                }
                _ => p.ident()?.to_owned(),
            };
            if entries.contains_key(&name) {
                return Err(t.span.error(format!("duplicate {key} entry {name}")));
            }
            if matches!(key, "focus" | "lenses" | "components") {
                p.mark(format!("guide.{key}.{name}"), t.span)?;
            }
            p.expect(":")?;
            let value = match key {
                "focus" => p.focus_spec(&name)?,
                "lenses" => p.guide_details(Some(&name))?,
                "components" => p.guide_details(None)?,
                "bind" => plain(p.ident()?),
                "params" | "fields" => plain(p.string()?),
                _ => unreachable!(),
            };
            entries.insert(name, value);
            Ok(())
        })?;
        if key == "focus" && entries.is_empty() {
            return Err(self.tokens[self.pos - 1].span.error("empty focus"));
        }
        Ok(Node::Object(entries))
    }

    // Unlike the outer guide, these two records have ordered fields.
    fn guide_details(&mut self, lens: Option<&str>) -> PResult<Node> {
        self.expect("{")?;
        let mut fields = Object::new();
        for key in ["label", "summary"] {
            if self.eat(key) {
                self.expect(":")?;
                fields.insert(key.into(), plain(self.string()?));
            }
        }
        if let Some(lens) = lens {
            if self.eat("when") {
                self.expect(":")?;
                fields.insert("when".into(), Node::Expr(self.expr()?));
            }
            self.expect("views")?;
            self.expect(":")?;
            let path = format!("guide.lenses.{lens}.views");
            fields.insert("views".into(), self.guide_list(Some(&path))?);
        } else if self.eat("fields") {
            self.expect(":")?;
            fields.insert("fields".into(), self.guide_map("fields")?);
        }
        self.expect("}")?;
        Ok(Node::Object(fields))
    }

    fn guide_note(&mut self) -> PResult<Node> {
        let mut note = Object::new();
        if self.eat("when") {
            self.note_condition = true;
            let when = self.expr();
            self.note_condition = false;
            note.insert("when".into(), Node::Expr(when?));
        }
        self.expect(":")?;
        note.insert("text".into(), plain(self.string()?));
        Ok(Node::Object(note))
    }

    fn pack_guide(&mut self, span: Span) -> PResult<()> {
        self.mark("guide".into(), span)?;
        self.note(SourceRole::Body);
        self.expect("{")?;
        let mut spec = Object::new();
        let mut notes = Vec::new();
        while !self.eat("}") {
            let start = self.here().span;
            let key = self.ident()?;
            if key == "note" {
                self.mark(format!("guide.notes.{}", notes.len()), start)?;
                notes.push(self.guide_note()?);
                continue;
            }
            self.mark(format!("guide.{key}"), start)?;
            self.expect(":")?;
            let value = match key {
                "title" | "role" => plain(self.string()?),
                "rules" => self.guide_list(None)?,
                "entry" => self.guide_list(Some("guide.entry"))?,
                "focus" | "lenses" | "components" => self.guide_map(key)?,
                _ => return Err(start.error(format!("unknown pack guide field {key}"))),
            };
            spec.insert(key.into(), value);
        }
        if !notes.is_empty() {
            spec.insert("notes".into(), Node::List(notes));
        }
        if !spec.is_empty() {
            self.unit.parsed.declarations.push(Declaration {
                section: "guide".into(),
                name: String::new(),
                spec,
            });
        }
        Ok(())
    }

    fn guide_bool(&mut self) -> PResult<Node> {
        let span = self.here().span;
        match self.ident()? {
            "true" => Ok(plain(true)),
            "false" => Ok(plain(false)),
            _ => Err(span.error("expected true or false")),
        }
    }

    pub(super) fn operation_guide(&mut self, path: &str, action: bool) -> PResult<Object> {
        let mut fields = Object::new();
        if !self.eat("guide") {
            return Ok(fields);
        }
        self.mark(format!("{path}.guide"), self.tokens[self.pos - 1].span)?;
        self.expect("{")?;
        while !self.eat("}") {
            let start = self.here().span;
            let key = self.ident()?;
            self.mark(format!("{path}.guide.{key}"), start)?;
            self.expect(":")?;
            let value = match key {
                "alias" | "label" | "summary" => plain(self.string()?),
                "when_blocked" | "after" | "lens" if action => plain(self.string()?),
                "when" => Node::Expr(self.expr()?),
                "confirm" if action => self.guide_bool()?,
                "hide_empty" if !action => self.guide_bool()?,
                "bind" | "params" => self.guide_map(key)?,
                "fields" if !action => self.guide_map(key)?,
                _ => return Err(start.error(format!("unknown guide field {key}"))),
            };
            fields.insert(key.into(), value);
        }
        if self.text() == "guide" {
            return Err(self.here().span.error("duplicate guide block"));
        }
        Ok(fields)
    }

    fn query_spec(&mut self, path: &str) -> PResult<Object> {
        let mut spec = object([("params", params_node(&self.params(false)?))]);
        if self.text() == "{" && self.peek(1).text == "guide" {
            self.query_open = Some(path.into());
        }
        let body = self.query();
        // Drain even on error so recovery cannot attach it to a later query.
        let guide = std::mem::take(&mut self.query_guide);
        spec.insert("body".into(), Node::Body(body?));
        if !guide.is_empty() {
            spec.insert("guide".into(), Node::Object(guide));
        }
        Ok(spec)
    }

    fn action(&mut self, params: &[(String, String)], path: &str, member: bool) -> PResult<Object> {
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
        // Member actions are inlined statements, not public ActionSpecs.
        if member && self.text() == "guide" {
            return Err(self.here().span.error("guide requires a public action"));
        }
        let guide = self.operation_guide(path, true)?;
        let (guards, body) = self.action_body(shadows)?;
        let mut spec = object([
            ("params", params_node(params)),
            ("required_perm", plain(permission)),
            ("body", Node::Body(body)),
        ]);
        if !guide.is_empty() {
            spec.insert("guide".into(), Node::Object(guide));
        }
        if !guards.is_empty() {
            spec.insert("guards".into(), Node::List(guards));
        }
        Ok(spec)
    }

    fn reaction(&mut self, span: Span) -> PResult<()> {
        let name = self.unit.reactions.to_string();
        self.mark(format!("reactions.{name}"), span)?;
        let mut spec = object([("on", plain(self.reference(SourceRole::Event)?))]);
        if self.eat("when") {
            spec.insert("where".into(), Node::Expr(self.expr()?));
        }
        self.note(SourceRole::Body);
        self.expect("{")?;
        spec.insert("body".into(), Node::Body(self.body(false)?));
        self.unit.parsed.declarations.push(Declaration {
            section: "reactions".into(),
            name,
            spec,
        });
        self.unit.reactions += 1;
        Ok(())
    }

    fn declaration(&mut self) -> PResult<()> {
        self.parameters.clear();
        let span = self.here().span;
        let kind = self.ident()?;
        if kind == "guide" {
            return self.pack_guide(span);
        }
        if kind == "verify" {
            return self.verification(span);
        }
        if kind == "on" {
            return self.reaction(span);
        }
        if matches!(kind, "node" | "edge") {
            if self.unit.initializers.is_empty() {
                self.mark_declaration("actions", "Initialize", span)?;
                self.mark("initializers".into(), span)?;
            }
            let stmt = self.entity(kind)?;
            self.unit.initializers.push((span, stmt));
            return Ok(());
        }
        if kind == "graph" {
            return Err(span
                .error("graph was removed; use top-level node/edge statements or a named action"));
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
        if matches!(kind, "component" | "fn") && self.text() == "<" {
            return self.generic_declaration(kind, section, &name, span);
        }
        if kind == "component" && self.eat("=") {
            self.mark_declaration("value_unions", &name, span)?;
            let mut branches = Map::new();
            loop {
                let start = self.here().span;
                let ty = self.reference(SourceRole::Type)?;
                let local = ty.rsplit('.').next().unwrap();
                // 分支名保留缩写，只把首字母改成小写；同名冲突必须由作者消除。
                let mut key = local.to_owned();
                if let Some(first) = key.get_mut(..1) {
                    first.make_ascii_lowercase();
                }
                if key.starts_with("__mw_") || branches.insert(key, json!(ty)).is_some() {
                    return Err(start.error("duplicate or invalid union branch"));
                }
                if !self.eat("|") {
                    break;
                }
            }
            if branches.len() < 2 {
                return Err(span.error("union requires at least two branches"));
            }
            self.unit.parsed.header["value_unions"][&name] = Value::Object(branches);
            return Ok(());
        }
        self.named_declaration(kind, section, &name, span, false)
    }

    pub(super) fn named_declaration(
        &mut self,
        kind: &str,
        section: &str,
        base: &str,
        span: Span,
        first_instance: bool,
    ) -> PResult<()> {
        let section = if kind == "component" && self.text() == "{" {
            "value_types"
        } else {
            section
        };
        let mut name = base.to_owned();
        let mut owner = None;
        let mut params = Vec::new();
        if kind == "component" && !self.type_args.is_empty() {
            if first_instance {
                self.mark_declaration(section, base, span)?;
            }
            name = self.instance_name(base, span)?;
        }
        // Reserve the declaration before any subordinate fields/guide marks,
        // so a repeated declaration points at both declarations, not a field.
        if !matches!(kind, "fn" | "action") {
            self.mark_declaration(section, &name, span)?;
        }
        let spec = match kind {
            "component" if section == "value_types" => {
                self.fields(&format!("{section}.{name}"), 0)?
            }
            "component" => self.component(&name)?,
            "facet" => {
                if !matches!(self.text(), "privileged" | "ordinary") {
                    return Err(self
                        .here()
                        .span
                        .error("facet requires privileged or ordinary"));
                }
                let privileged = self.ident()? == "privileged";
                let mut spec = self.fields(&format!("{section}.{name}"), 0)?;
                spec.insert("privileged".into(), plain(privileged));
                spec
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
            "query" | "view" => self.query_spec(&format!("{section}.{name}"))?,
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
                    let receiver = self.ident()?;
                    owner = Some(if self.text() == "<" {
                        self.specialization(receiver)?
                    } else {
                        receiver.to_owned()
                    });
                }
                if let Some(component) = &owner {
                    self.mark(format!("members.{component}.{name}"), span)?;
                } else {
                    if !self.type_args.is_empty() {
                        if first_instance {
                            self.mark_declaration(section, base, span)?;
                        }
                        name = self.instance_name(base, span)?;
                    }
                    self.mark_declaration(section, &name, span)?;
                }
                if kind == "action" {
                    self.action(&params, &format!("{section}.{name}"), owner.is_some())?
                } else {
                    if owner.is_none()
                        && (reserved(base)
                            || builtin(base)
                            || matches!(base, "get" | "has" | "choose"))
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
        if kind == "fn" || owner.is_some() {
            // Use the same ordered signature IR for all functions. An empty
            // component denotes an ordinary fn and never binds a receiver.
            self.unit.parsed.members.push(Member {
                span,
                kind: kind.into(),
                component: owner.unwrap_or_default(),
                name,
                params,
                spec,
            });
        } else {
            self.unit.parsed.declarations.push(Declaration {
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

    pub(super) fn document(mut self, mut errors: Option<&mut Vec<Diagnostic>>) -> PResult<()> {
        let mut imports = matches!(self.mode, Mode::Standalone);
        if imports {
            self.begin_item();
            match self.expect("pack").and_then(|_| self.header()) {
                Ok((id, version)) => {
                    self.unit.parsed.header["pack"] = json!({"id": id, "version": version});
                    self.end_item(true);
                }
                Err(e) => self.synchronize(0, e, errors.as_deref_mut())?,
            }
        }
        let mut seen = BTreeSet::new();
        let mut deps = Vec::new();
        while !self.text().is_empty() {
            self.begin_item();
            let start = self.pos;
            let result =
                if matches!(self.mode, Mode::Member(_)) && matches!(self.text(), "pack" | "use") {
                    Err(self.here().span.error(format!(
                        "'{}' is not allowed in a package member; move metadata to pack.toml",
                        self.text()
                    )))
                } else if imports && self.eat("use") {
                    self.dependency(&mut seen, &mut deps)
                } else {
                    imports = false;
                    self.declaration()
                };
            match result {
                Ok(()) => {
                    self.end_item(true);
                    self.unit
                        .parsed
                        .locations
                        .extend(std::mem::take(&mut self.pending));
                }
                Err(e) => self.synchronize(start + 1, e, errors.as_deref_mut())?,
            }
        }
        if !deps.is_empty() {
            self.unit.parsed.header["requires"] = Value::Array(deps);
        }
        Ok(())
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
            // A local value declaration may also consume `component Name`
            // before `on` reveals the start of a new entity component.
            let consumed_keyword = self.source_items.is_some()
                && (self.pos + 1 == failed_at
                    || (self.pos + 2 == failed_at
                        && t.text == "component"
                        && self.peek(2).text == "on"))
                && t.span.line > line
                && is_ident(self.peek(1).text);
            if (self.pos >= failed_at || consumed_keyword)
                && (braces == 0 || t.span.line > line)
                && (section(t.text).is_some()
                    || matches!(t.text, "use" | "verify")
                    || matches!(self.mode, Mode::Member(_)) && t.text == "pack")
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
