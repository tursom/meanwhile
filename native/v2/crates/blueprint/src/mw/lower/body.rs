use super::*;
use std::fmt::Write;

// IR maps sort by key. Visit independent expressions in source order for
// diagnostics and the external-call side table (including record fields).
fn position(node: &Node) -> usize {
    match node {
        Node::Expr(e) => e.span.start,
        Node::Object(o) => o.values().map(position).min().unwrap_or(usize::MAX),
        Node::Components(items) => items.first().map_or(usize::MAX, |(span, _, _)| span.start),
        Node::List(items) => items.first().map_or(usize::MAX, position),
        Node::Json(_) | Node::Body(_) | Node::Arms(_) => usize::MAX,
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
        self.slots.clear();
        if let Some(Node::Json(Value::Object(params))) = d.spec.get("params") {
            self.slots.extend(params.keys().cloned());
        }
        let mut scope = Scope {
            permission: d.spec.get("required_perm").map(text),
            ..Scope::default()
        };
        let mut spec = Map::new();
        for (key, node) in &d.spec {
            if key != "guards" && key != "body" && key != "checks" {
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

    pub(super) fn value(
        &mut self,
        node: &Node,
        path: &str,
        scope: &mut Scope<'_>,
    ) -> Result<Value> {
        match node {
            Node::Json(v) => {
                if let Some(call) = self.calls.last() {
                    self.charge_metadata(self.symbols[call].member.span, metadata_size(v))?;
                }
                Ok(v.clone())
            }
            Node::Expr(e) => self.expression_value(e, path, scope),
            Node::Components(items) => {
                let mut result = Map::new();
                for (span, name, fields) in items {
                    self.charge(*span, 0)?;
                    self.writable_fields(name, fields, *span)?;
                    let base = format!("{path}.{name}");
                    self.location(&base, *span)?;
                    result.insert(name.clone(), self.value(fields, &base, scope)?);
                }
                Ok(Value::Object(result))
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
            Node::Body(_) | Node::Arms(_) => {
                unreachable!("statement bodies require their own scope")
            }
        }
    }

    fn expression_value(&mut self, e: &Expr, path: &str, scope: &mut Scope<'_>) -> Result<Value> {
        self.location(path, e.span)?;
        let text = self.render(e, scope)?;
        self.charge(e.span, text.chars().count())?;
        Ok(Value::String(text))
    }

    fn writable(&self, stmt: &Object, span: Span) -> Result<()> {
        let Some(component) = stmt.get("component").map(text) else {
            return Ok(());
        };
        if let Some(fields) = stmt.get("fields") {
            self.writable_fields(component, fields, span)?;
        } else if let Some(field) = stmt.get("field") {
            self.writable_field(component, text(field), span)?;
        }
        Ok(())
    }

    fn writable_fields(&self, component: &str, fields: &Node, span: Span) -> Result<()> {
        if let Node::Object(fields) = fields {
            for (field, _) in ordered(fields) {
                self.writable_field(component, field, span)?;
            }
        }
        Ok(())
    }

    fn writable_field(&self, component: &str, field: &str, span: Span) -> Result<()> {
        let key = format!("{component}.{field}");
        if !component.contains('.') && self.symbols.contains_key(&key) {
            return Err(span.error(format!("{key} is not a writable field")));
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
        let mut public_locals = Vec::new();
        for (span, stmt) in body {
            // Inlining can concatenate individually legal block nests.
            if depth >= 96 {
                return Err(span.error("source nesting limit exceeded"));
            }
            self.charge(*span, 0)?;
            let op = text(&stmt["op"]);
            if op == "call" {
                self.inline(expression(&stmt["call"]), &mut scope, path, out, depth)?;
                continue;
            }
            if op == "match" {
                self.match_statement(*span, stmt, &mut scope, path, out, depth)?;
                scope.present.clear();
                continue;
            }
            let p = format!("{path}.{}", out.len());
            self.location(&p, *span)?;
            self.writable(stmt, *span)?;
            // Inlined member locals cannot alias the caller's slots or another
            // expansion. Neither an initializer nor a loop seed sees its binding.
            let key = if op == "let" { "name" } else { "bind" };
            let binding = if let Some(name) = stmt.get(key) {
                let name = text(name);
                if scope.closed {
                    Some((name.to_owned(), self.local()))
                } else {
                    self.slots.insert(name.to_owned());
                    if op != "for_each_edge" {
                        public_locals.push(name);
                    }
                    None
                }
            } else {
                None
            };
            // Only a whole let initializer draws. Never hoist a draw out of
            // a short-circuit expression or change an existing local fn.
            let draw = op == "let" && !self.symbols.contains_key("random") && {
                let e = expression(&stmt["value"]);
                e.kind == "call" && e.name == "random"
            };
            let mut result = Map::new();
            for (key, node) in ordered(stmt) {
                let subpath = format!("{p}.{key}");
                let value = match node {
                    Node::Expr(e) if draw => {
                        let [low, high] = e.args.as_slice() else {
                            return Err(e.span.error("random expects two integer bounds"));
                        };
                        for (field, bound) in [("low", low), ("high", high)] {
                            let value =
                                self.expression_value(bound, &format!("{p}.{field}"), &mut scope)?;
                            result.insert(field.into(), value);
                        }
                        continue;
                    }
                    Node::Body(nested) => {
                        let mut inner = Scope {
                            bindings: scope.bindings.clone(),
                            closed: scope.closed,
                            permission: scope.permission,
                            node: scope.node || op == "for_each",
                            step: scope.step || op == "step_loop",
                            present: BTreeSet::new(),
                        };
                        if op == "for_each_edge" {
                            let mut slot = text(&stmt["bind"]);
                            if let Some((name, local)) = &binding {
                                inner.bindings.insert(name.clone(), local.clone());
                                slot = local;
                            }
                            inner
                                .present
                                .insert((slot.to_owned(), text(&stmt["component"]).to_owned()));
                        }
                        let mut statements = Vec::new();
                        self.body(nested, &subpath, inner, &mut statements, depth + 1)?;
                        if op == "for_each_edge" && !scope.closed {
                            self.slots.remove(text(&stmt["bind"]));
                        }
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
            if draw {
                result.insert("op".into(), json!("random"));
            }
            if matches!(op, "guard" | "require") {
                self.assume(expression(&stmt["expr"]), &mut scope)?;
            } else if op != "let" {
                scope.present.clear();
            }
            if let Some((name, local)) = binding {
                result.insert(key.into(), Value::String(local.clone()));
                if op != "for_each_edge" {
                    scope.bindings.insert(name, local);
                }
            }
            if let Some(Value::Object(components)) = result.get("components") {
                let slot = result["bind"].as_str().unwrap();
                for component in components.keys() {
                    scope.present.insert((slot.to_owned(), component.clone()));
                }
            }
            out.push(Value::Object(result));
        }
        for name in public_locals {
            self.slots.remove(name);
        }
        Ok(())
    }

    fn match_statement(
        &mut self,
        span: Span,
        stmt: &Object,
        scope: &mut Scope<'_>,
        path: &str,
        out: &mut Vec<Value>,
        depth: usize,
    ) -> Result<()> {
        let Node::Arms(arms) = &stmt["arms"] else {
            unreachable!()
        };
        let subject = stmt.get("subject").map(expression);
        // Only destructuring needs the value after selection. In particular,
        // never re-read a component or re-expand a call in a selected arm.
        let mut snapshot = None;
        let mut selector = if let Some(expr) = subject {
            let value = if arms.iter().any(|(test, _)| test.binder().is_some()) {
                let p = format!("{path}.{}", out.len());
                self.location(&p, expr.span)?;
                let value = self.expression_value(expr, &format!("{p}.value"), scope)?;
                let slot = self.local();
                out.push(json!({"op":"let", "name":slot, "value":value}));
                snapshot = Some(slot.clone());
                slot
            } else {
                self.render(expr, scope)?
            };
            format!("__mw_match({value}")
        } else {
            "__mw_when(".to_owned()
        };
        let p = format!("{path}.{}", out.len());
        self.location(&p, span)?;
        self.location(&format!("{p}.selector"), span)?;
        // Visit each test immediately before its block to retain source order
        // in diagnostics and the external-call table.
        let mut blocks = Vec::with_capacity(arms.len());
        for (i, (test, body)) in arms.iter().enumerate() {
            self.charge(test.span, 0)?;
            if subject.is_some() || i > 0 {
                selector.push_str(", ");
            }
            let binder = test.binder().map(|_| self.local());
            self.render_test(
                test,
                subject.is_some(),
                binder.as_deref(),
                scope,
                &mut selector,
            )?;
            write!(selector, "{i}").unwrap();
            let arm_path = format!("{p}.arms.{i}");
            self.location(&arm_path, test.span)?;
            // The whole frame can be wide even when each arm has a single
            // statement. Bound the cost of copying it during expansion.
            self.charge_metadata(test.span, (scope.present.len() + scope.bindings.len()) * 64)?;
            let mut inner = scope.clone();
            let mut block = Vec::new();
            if let Some(slot) = binder {
                let saved = snapshot.as_deref().unwrap();
                let value = format!("__mw_payload({saved}, \"{}\")", test.name);
                self.charge(test.span, value.chars().count())?;
                self.location(&format!("{arm_path}.0"), test.span)?;
                self.location(&format!("{arm_path}.0.value"), test.span)?;
                block.push(json!({"op":"let", "name":slot, "value":value}));
                inner.bindings.insert(test.binder().unwrap().into(), slot);
            } else if subject.is_none() {
                self.assume(test, &mut inner)?;
            }
            self.body(body, &arm_path, inner, &mut block, depth + 1)?;
            blocks.push(Value::Array(block));
        }
        selector.push(')');
        self.charge(span, selector.chars().count())?;
        let mut result = json!({"op":"match", "selector":selector});
        result["arms"] = Value::Array(blocks);
        out.push(result);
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
        // Inline only stable arguments; use an explicit let for a snapshot.
        if call
            .args
            .iter()
            .any(|e| !matches!(e.kind, "var" | "literal" | "enum"))
        {
            return Err(call
                .span
                .error("call requires stable arguments (parameters or literals)"));
        }
        let args = call
            .args
            .iter()
            .enumerate()
            .map(|(i, e)| {
                // Bind shorthand at the call site. Otherwise textual substitution
                // lets a field in the body infer a different same-spelled enum.
                if i > 0 && e.kind == "enum" && e.name.starts_with('.') {
                    let ty = &m.params[i - 1].1;
                    let ty = ty
                        .strip_prefix("optional(")
                        .and_then(|s| s.strip_suffix(')'))
                        .unwrap_or(ty);
                    let bound = Expr {
                        span: e.span,
                        kind: "enum",
                        name: format!("{ty}{}", e.name),
                        args: vec![],
                    };
                    self.render(&bound, scope)
                } else {
                    self.render(e, scope)
                }
            })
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
            bindings,
            closed: true,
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
        };
        let mut args = vec![var("__mw_receiver")];
        self.slots.clear();
        for (key, ty) in &m.params {
            self.slots.insert(key.clone());
            args.push(var(key));
            params[key] = Value::String(ty.clone());
        }
        let call = Expr {
            span: m.span,
            kind: "method",
            name,
            args,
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
