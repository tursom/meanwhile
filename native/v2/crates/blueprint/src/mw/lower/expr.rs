use super::*;

impl Lower<'_> {
    fn variable<'s>(&mut self, e: &'s Expr, scope: &'s Scope<'_>) -> Result<&'s str> {
        let Some(bindings) = scope.bindings else {
            return Ok(&e.name);
        };
        let local = match e.name.as_str() {
            "node" => scope.node,
            "start" | "end" | "checkpoint" => scope.step,
            _ => false,
        };
        let value = if local {
            &e.name
        } else {
            bindings
                .get(&e.name)
                .ok_or_else(|| e.span.error(format!("unbound member variable {}", e.name)))?
        };
        self.charge(e.span, value.chars().count())?;
        Ok(value)
    }

    // Only successful tests on stable slots prove presence. Return just the
    // additions so an `and` RHS can roll them back without copying the scope.
    pub(super) fn assume(
        &mut self,
        e: &Expr,
        scope: &mut Scope<'_>,
    ) -> Result<Vec<(String, String)>> {
        let mut added = Vec::new();
        let mut stack = vec![e];
        while let Some(e) = stack.pop() {
            if e.kind == "binary" && e.name == "and" {
                stack.push(&e.args[1]);
                stack.push(&e.args[0]);
            } else if e.kind == "has" && e.args[0].kind == "var" {
                let fact = (self.variable(&e.args[0], scope)?.to_owned(), e.name.clone());
                if scope.present.insert(fact.clone()) {
                    added.push(fact);
                }
            }
        }
        Ok(added)
    }

    fn check_call(&mut self, e: &Expr) -> Result<()> {
        let name = e.name.as_str();
        if name.rsplit('.').next().unwrap().starts_with("__mw_") || matches!(name, "has" | "get") {
            return Err(e.span.error(format!("not a source function: {name}")));
        }
        if let Some(params) = self.predicates.get(name) {
            // The parser rejects duplicate keys and mixed calling conventions.
            if e.args.len() != params.len()
                || e.keys.len() != params.len()
                || e.keys.iter().any(|key| !params.contains_key(key))
            {
                let expected = self.doc.parameter_names(name, params);
                return Err(e
                    .span
                    .error(format!("{name} expects named arguments: {expected}")));
            }
        } else if builtin(name) || self.capabilities.contains(name) {
            if !e.keys.is_empty() {
                return Err(e.span.error(format!("{name} expects positional arguments")));
            }
        } else if !name.contains('.') {
            return Err(e.span.error(format!(
                "unknown local function {name}; qualify dependency names with ::"
            )));
        } else {
            self.doc.external_calls.push(ExternalCall {
                span: e.span,
                name: e.name.clone(),
                keys: e.keys.clone(),
                arity: e.args.len(),
            });
        }
        Ok(())
    }

    pub(super) fn render(&mut self, e: &Expr, scope: &mut Scope<'_>) -> Result<String> {
        let mut out = String::new();
        self.render_into(e, scope, 0, &mut out)?;
        Ok(out)
    }

    // Append directly: a long subtree is never repeatedly formatted at its ancestors.
    fn render_into(
        &mut self,
        e: &Expr,
        scope: &mut Scope<'_>,
        minimum: u8,
        out: &mut String,
    ) -> Result<()> {
        self.charge(e.span, 0)?;
        let name = e.name.as_str();
        let prec = match e.kind {
            "binary" => precedence(name),
            "unary" if name == "not" => 3,
            "unary" => 7,
            "lacks" => 3,
            _ => u8::MAX,
        };
        if prec < minimum {
            out.push('(');
        }
        match e.kind {
            "literal" => out.push_str(name),
            "var" => out.push_str(self.variable(e, scope)?),
            "binary" => {
                let left = &e.args[0];
                self.render_into(left, scope, prec + u8::from(prec == 4), out)?;
                out.push(' ');
                out.push_str(name);
                out.push(' ');
                let added = if name == "and" {
                    self.assume(left, scope)?
                } else {
                    Vec::new()
                };
                self.render_into(&e.args[1], scope, prec + 1, out)?;
                for fact in added {
                    scope.present.remove(&fact);
                }
            }
            "unary" => {
                out.push_str(if name == "not" { "not " } else { "-" });
                self.render_into(&e.args[0], scope, prec, out)?;
            }
            "has" | "lacks" => {
                out.push_str(if e.kind == "lacks" {
                    "not has("
                } else {
                    "has("
                });
                self.render_into(&e.args[0], scope, 0, out)?;
                out.push_str(", ");
                out.push_str(name);
                out.push(')');
            }
            "call" => {
                self.check_call(e)?;
                out.push_str(name);
                out.push('(');
                let mut args: Vec<_> = e.args.iter().enumerate().collect();
                if !e.keys.is_empty() {
                    args.sort_unstable_by_key(|(i, _)| &e.keys[*i]);
                }
                for (i, (_, arg)) in args.into_iter().enumerate() {
                    if i != 0 {
                        out.push_str(", ");
                    }
                    self.render_into(arg, scope, 0, out)?;
                }
                out.push(')');
            }
            "field" if !self.symbols.contains_key(name) => {
                out.push_str("get(");
                self.render_into(&e.args[0], scope, 0, out)?;
                out.push_str(", ");
                out.push_str(name);
                out.push(')');
            }
            "field" | "method" => {
                let m = self.resolve(e, if e.kind == "field" { "property" } else { "fn" })?;
                out.push_str(&self.symbols[name].name);
                out.push('(');
                let start = out.len();
                self.render_into(&e.args[0], scope, 0, out)?;
                let end = out.len();
                for arg in &e.args[1..] {
                    out.push_str(", ");
                    self.render_into(arg, scope, 0, out)?;
                }
                if !self.symbols[name].checked_by_read
                    && !scope
                        .present
                        .contains(&(out[start..end].to_owned(), m.component.clone()))
                {
                    return Err(e.span.error(format!(
                        "guard the receiver with has {} before reading {name}",
                        m.component
                    )));
                }
                out.push(')');
            }
            _ => {
                return Err(e
                    .span
                    .error("expected a component field, property or function"))
            }
        }
        if prec < minimum {
            out.push(')');
        }
        Ok(())
    }
}
