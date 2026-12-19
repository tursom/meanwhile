use super::*;

// IR maps sort by key. Visit independent expressions in source order for
// diagnostics and the external-call side table (including record fields).
fn position(node: &Node) -> usize {
    match node {
        Node::Expr(e) => e.span.start,
        Node::Object(o) => o.values().map(position).min().unwrap_or(usize::MAX),
        Node::List(items) => items.first().map_or(usize::MAX, position),
        Node::Json(_) | Node::Body(_) => usize::MAX,
    }
}

fn ordered(object: &Object) -> Vec<(&String, &Node)> {
    let mut entries: Vec<_> = object.iter().collect();
    entries.sort_by_key(|(_, node)| position(node));
    entries
}

// Count large plain values (claim paths, qualified names, graph filters) that
// can be copied by inlining without passing through the expression budget.
fn metadata_size(value: &Value) -> usize {
    match value {
        Value::String(s) => s.len(),
        Value::Array(a) => {
            a.len() * std::mem::size_of::<Value>() + a.iter().map(metadata_size).sum::<usize>()
        }
        Value::Object(o) => o.values().map(metadata_size).sum(),
        _ => 0,
    }
}

impl Lower<'_> {
    pub(super) fn declaration(&mut self, d: &Declaration) -> Result<()> {
        let path = format!("{}.{}", d.section, d.name);
        let mut scope = Scope {
            permission: d.spec.get("required_perm").map(text),
            ..Scope::default()
        };
        let mut spec = Map::new();
        for (key, node) in &d.spec {
            if key != "guards" && key != "body" {
                spec.insert(
                    key.clone(),
                    self.value(node, &format!("{path}.{key}"), &mut scope)?,
                );
            }
        }
        if d.spec.contains_key("guards") {
            let mut list = Vec::new();
            for (i, guard) in guards(&d.spec).iter().enumerate() {
                list.push(self.value(guard, &format!("{path}.guards.{i}"), &mut scope)?);
                self.assume(expression(guard), &mut scope)?;
            }
            spec.insert("guards".into(), Value::Array(list));
        }
        if let Some(Node::Body(body)) = d.spec.get("body") {
            let mut out = Vec::new();
            self.body(body, &format!("{path}.body"), scope, &mut out, 0)?;
            spec.insert("body".into(), Value::Array(out));
        }
        if d.section == "reactions" {
            let reactions = self
                .doc
                .doc
                .as_object_mut()
                .unwrap()
                .entry("reactions")
                .or_insert_with(|| json!([]));
            reactions.as_array_mut().unwrap().push(Value::Object(spec));
        } else {
            self.doc.doc[&d.section][&d.name] = Value::Object(spec);
        }
        Ok(())
    }

    fn value(&mut self, node: &Node, path: &str, scope: &mut Scope<'_>) -> Result<Value> {
        match node {
            Node::Json(v) => {
                if let Some(call) = self.calls.last() {
                    self.charge_metadata(self.symbols[call].member.span, metadata_size(v))?;
                }
                Ok(v.clone())
            }
            Node::Expr(e) => {
                self.location(path, e.span)?;
                let text = self.render(e, scope)?;
                self.charge(e.span, text.chars().count())?;
                Ok(Value::String(text))
            }
            Node::Object(object) => {
                let mut result = Map::new();
                for (key, node) in ordered(object) {
                    result.insert(
                        key.clone(),
                        self.value(node, &format!("{path}.{key}"), scope)?,
                    );
                }
                Ok(Value::Object(result))
            }
            Node::List(items) => {
                let mut result = Vec::with_capacity(items.len());
                for (i, node) in items.iter().enumerate() {
                    result.push(self.value(node, &format!("{path}.{i}"), scope)?);
                }
                Ok(Value::Array(result))
            }
            Node::Body(_) => unreachable!("statement bodies require their own scope"),
        }
    }

    fn writable(&self, stmt: &Object, span: Span) -> Result<()> {
        let Some(component) = stmt.get("component").map(text) else {
            return Ok(());
        };
        // Qualified components cannot have local members.
        if component.contains('.') {
            return Ok(());
        }
        let check = |field: &str| {
            let key = format!("{component}.{field}");
            if self.symbols.contains_key(&key) {
                return Err(span.error(format!("{key} is not a writable field")));
            }
            Ok(())
        };
        if let Some(Node::Object(fields)) = stmt.get("fields") {
            for (field, _) in ordered(fields) {
                check(field)?;
            }
        } else {
            check(text(&stmt["field"]))?;
        }
        Ok(())
    }

    fn location(&mut self, path: &str, span: Span) -> Result<()> {
        self.charge_metadata(span, path.len())?;
        self.doc.locations.insert(path.into(), span);
        Ok(())
    }

    fn charge_metadata(&mut self, span: Span, size: usize) -> Result<()> {
        self.metadata = self
            .metadata
            .checked_sub(size)
            .ok_or_else(|| span.error("member expansion exceeds blueprint budget"))?;
        Ok(())
    }

    fn body(
        &mut self,
        body: &Body,
        path: &str,
        mut scope: Scope<'_>,
        out: &mut Vec<Value>,
        depth: usize,
    ) -> Result<()> {
        for (span, stmt) in body {
            // Inlining can concatenate individually legal loop nests.
            if depth >= 96 {
                return Err(span.error("source nesting limit exceeded"));
            }
            self.charge(*span, 0)?;
            let op = text(&stmt["op"]);
            if op == "call" {
                self.inline(expression(&stmt["call"]), &mut scope, path, out, depth)?;
                continue;
            }
            let p = format!("{path}.{}", out.len());
            self.location(&p, *span)?;
            self.writable(stmt, *span)?;
            let mut result = Map::new();
            for (key, node) in ordered(stmt) {
                let subpath = format!("{p}.{key}");
                let value = match node {
                    Node::Body(nested) => {
                        let inner = Scope {
                            bindings: scope.bindings,
                            permission: scope.permission,
                            node: scope.node || op == "for_each",
                            step: scope.step || op == "step_loop",
                            ..Scope::default()
                        };
                        let mut statements = Vec::new();
                        self.body(nested, &subpath, inner, &mut statements, depth + 1)?;
                        Value::Array(statements)
                    }
                    _ if key == "graph" => self.value(node, &subpath, &mut Scope::default())?,
                    _ => {
                        if op == "project" && key == "fields" {
                            if let Some(test) = stmt.get("where") {
                                self.assume(expression(test), &mut scope)?;
                            }
                        }
                        self.value(node, &subpath, &mut scope)?
                    }
                };
                result.insert(key.clone(), value);
            }
            out.push(Value::Object(result));
            if op == "guard" {
                self.assume(expression(&stmt["expr"]), &mut scope)?;
            } else {
                scope.present.clear();
            }
        }
        Ok(())
    }

    fn inline(
        &mut self,
        call: &Expr,
        scope: &mut Scope<'_>,
        path: &str,
        out: &mut Vec<Value>,
        depth: usize,
    ) -> Result<()> {
        let m = self.resolve(call, "action")?;
        if scope.permission != Some(text(&m.spec["required_perm"])) {
            return Err(call
                .span
                .error("call requires an enclosing action with the same permission"));
        }
        if self.calls.len() >= 32 || self.calls.contains(&call.name) {
            return Err(call.span.error(format!(
                "recursive or excessively deep call to {}",
                call.name
            )));
        }
        // A field read could change between statements; blueprint/2 has no capture slots.
        if call
            .args
            .iter()
            .any(|e| !matches!(e.kind, "var" | "literal"))
        {
            return Err(call
                .span
                .error("call requires stable arguments (parameters or literals)"));
        }
        let args = call
            .args
            .iter()
            .map(|e| self.render(e, scope))
            .collect::<Result<Vec<_>>>()?;
        if args.iter().any(|a| {
            matches!(
                a.as_str(),
                "node" | "edge" | "acc" | "self" | "start" | "end" | "checkpoint"
            )
        }) {
            return Err(call
                .span
                .error("call cannot capture an implicit loop binding"));
        }
        let check = format!("{}({})", self.symbols[&call.name].name, args.join(", "));
        self.charge(call.span, check.chars().count())?;
        self.location(&format!("{path}.{}", out.len()), call.span)?;
        out.push(json!({"op": "guard", "expr": check}));

        // The call consumes all caller presence facts, even when its body is empty.
        let mut present = std::mem::take(&mut scope.present);
        present.insert((args[0].clone(), m.component.clone()));
        let bindings = std::iter::once("self".to_owned())
            .chain(m.params.iter().map(|(k, _)| k.clone()))
            .zip(args)
            .collect();
        let mut inner = Scope {
            bindings: Some(&bindings),
            present,
            permission: scope.permission,
            ..Scope::default()
        };
        self.calls.push(call.name.clone());
        for guard in guards(&m.spec) {
            let p = format!("{path}.{}", out.len());
            self.location(&p, expression(guard).span)?;
            let expr = self.value(guard, &format!("{p}.expr"), &mut inner)?;
            out.push(json!({"op": "guard", "expr": expr}));
            self.assume(expression(guard), &mut inner)?;
        }
        let Node::Body(body) = &m.spec["body"] else {
            unreachable!()
        };
        self.body(body, path, inner, out, depth)?;
        self.calls.pop();
        self.checked.insert(call.name.clone());
        Ok(())
    }

    // Uncalled actions still need native type checking, but must never become
    // public actions or be serialized into the wire document.
    pub(super) fn validate_action(&mut self, m: &Member) -> Result<()> {
        let name = member_key(m);
        let mut symbol = self.symbols[&name].name.clone();
        while self.doc.doc["actions"].get(&symbol).is_some() {
            symbol.push('_');
        }
        let path = format!("actions.{symbol}");
        self.doc.locations.insert(path.clone(), m.span);
        let mut params = json!({"__mw_receiver": self.receiver(m)});
        let var = |name: &str| Expr {
            span: m.span,
            kind: "var",
            name: name.into(),
            args: vec![],
            keys: vec![],
        };
        let mut args = vec![var("__mw_receiver")];
        for (key, ty) in &m.params {
            args.push(var(key));
            params[key] = Value::String(ty.clone());
        }
        let call = Expr {
            span: m.span,
            kind: "method",
            name,
            args,
            keys: vec![],
        };
        let permission = text(&m.spec["required_perm"]);
        let mut scope = Scope {
            permission: Some(permission),
            ..Scope::default()
        };
        let mut body = Vec::new();
        self.inline(&call, &mut scope, &format!("{path}.body"), &mut body, 0)?;
        let mut action = json!({"params": params, "required_perm": permission});
        action["body"] = Value::Array(body);
        self.doc.validation_actions.insert(symbol, action);
        Ok(())
    }
}
