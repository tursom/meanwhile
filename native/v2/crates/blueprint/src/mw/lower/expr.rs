use super::*;
use std::fmt::Write;

const ITEM_SLOT: &str = "__mw_item";

impl Lower<'_> {
    fn variable<'s>(&mut self, e: &'s Expr, scope: &'s Scope<'_>) -> Result<&'s str> {
        if e.kind == "item" {
            return Ok(ITEM_SLOT);
        }
        if e.name == ITEM_SLOT {
            return Err(e.span.error("reserved collection binding"));
        }
        // A generated snapshot or member local is never a source variable.
        if e.name.starts_with("__mw_local") {
            return Err(e.span.error("reserved member-local binding"));
        }
        let local = match e.name.as_str() {
            "node" => scope.node,
            "start" | "end" | "checkpoint" => scope.step,
            _ => false,
        };
        let value = if let Some(value) = scope.bindings.get(&e.name) {
            value
        } else if local || !scope.closed {
            return Ok(&e.name);
        } else {
            return Err(e.span.error(format!("unbound member variable {}", e.name)));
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
            } else if e.kind == "has" && matches!(e.args[0].kind, "var" | "item") {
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
        if name.starts_with("__mw_generic_recipe_call_") {
            return Ok(());
        }
        if name == "random" && !self.symbols.contains_key(name) {
            return Err(e
                .span
                .error("random requires a separate let binding in an action or reaction"));
        }
        let local = name.rsplit('.').next().unwrap();
        if (local.starts_with("__mw_") && !local.starts_with(super::super::GENERIC_PREFIX))
            || matches!(name, "has" | "get")
        {
            return Err(e.span.error(format!("not a source function: {name}")));
        }
        if name == "choose" {
            return Err(e
                .span
                .error("choose was removed; use match { ok => a, _ => b }"));
        }
        if name.contains('.') {
            self.doc.external_calls.push(ExternalCall {
                span: e.span,
                name: e.name.clone(),
                keys: Vec::new(),
                arity: e.args.len(),
            });
        } else if !builtin(name) && self.doc.doc["natives"].get(name).is_none() {
            let Some(symbol) = self.symbols.get(name) else {
                // Existing local functions named str take priority over the cast.
                if name == "str" {
                    return Ok(());
                }
                if let Some(message) = super::super::unknown_specialization(name) {
                    return Err(e.span.error(message));
                }
                return Err(e.span.error(format!(
                    "unknown local function {name}; qualify dependency names with ::"
                )));
            };
            let arity = symbol.member.params.len();
            if e.args.len() != arity {
                return Err(e.span.error(format!("{name} expects {arity} arguments")));
            }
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
            "key" => {
                out.push_str("__mw_key(");
                self.render_into(&e.args[0], scope, 0, out)?;
                out.push_str(", ");
                self.render_into(&e.args[1], scope, 0, out)?;
                out.push(')');
            }
            "member" => {
                out.push_str("__mw_member(");
                self.render_into(&e.args[0], scope, 0, out)?;
                write!(out, ", {})", json!(name)).unwrap();
            }
            "enum" => {
                // Both parts contain only identifiers and package separators.
                let (ty, member) = name.rsplit_once('.').expect("enum member");
                write!(out, "__mw_enum(\"{ty}\", \"{member}\")").unwrap();
            }
            "var" | "item" => out.push_str(self.variable(e, scope)?),
            "candidate" => out.push_str("edge"),
            "endpoint" => {
                out.push_str(if name == "source" {
                    "__mw_source("
                } else {
                    "__mw_target("
                });
                self.render_into(&e.args[0], scope, 0, out)?;
                out.push(')');
            }
            "collect" => self.render_collection(e, scope, out)?,
            "exists" => {
                out.push_str("__mw_exists(");
                self.render_into(&e.args[0], scope, 0, out)?;
                out.push_str(", ");
                self.render_into(&e.args[1], scope, 0, out)?;
                out.push_str(", ");
                out.push_str(name);
                out.push_str(", ");
                let fact = ("edge".to_owned(), e.name.clone());
                let added = scope.present.insert(fact.clone());
                self.render_into(&e.args[2], scope, 0, out)?;
                if added {
                    scope.present.remove(&fact);
                }
                out.push(')');
            }
            "conditions" | "match" => self.render_match(e, scope, out)?,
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
            "call" | "record" | "list" => {
                if e.kind == "call" {
                    self.check_call(e)?;
                    out.push_str(name);
                } else {
                    out.push_str(if e.kind == "record" {
                        "__mw_record"
                    } else {
                        "__mw_list"
                    });
                }
                out.push('(');
                for (i, arg) in e.args.iter().enumerate() {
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
            "field" => {
                return Err(e
                    .span
                    .error(format!("{name} is not a field; function calls require ()")));
            }
            "method" => {
                let m = self.resolve(e, "fn")?;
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
            _ => return Err(e.span.error("expected a component field or function")),
        }
        if prec < minimum {
            out.push(')');
        }
        Ok(())
    }

    fn render_collection(
        &mut self,
        e: &Expr,
        scope: &mut Scope<'_>,
        out: &mut String,
    ) -> Result<()> {
        let [source, filter, value] = e.args.as_slice() else {
            unreachable!()
        };
        out.push_str("__mw_collect(");
        out.push_str(&e.name);
        out.push_str(", ");
        out.push_str(source.kind);
        out.push_str(", ");
        out.push_str(&source.name);
        out.push_str(", ");
        self.render_into(&source.args[0], scope, 0, out)?;
        out.push_str(", ");

        // A relation binds the opposite node, not the edge carrying the component.
        let mut added = Vec::new();
        if source.kind == "nodes" {
            let fact = (ITEM_SLOT.to_owned(), source.name.clone());
            if scope.present.insert(fact.clone()) {
                added.push(fact);
            }
        }
        self.render_into(filter, scope, 0, out)?;
        out.push_str(", ");
        added.extend(self.assume(filter, scope)?);
        self.render_into(value, scope, 0, out)?;
        for fact in added {
            scope.present.remove(&fact);
        }
        out.push(')');
        Ok(())
    }

    pub(super) fn render_test(
        &mut self,
        test: &Expr,
        subject: bool,
        binder: Option<&str>,
        scope: &mut Scope<'_>,
        out: &mut String,
    ) -> Result<()> {
        if subject {
            out.push_str("__mw_case(");
            if let Some(name) = binder {
                write!(out, "__mw_variant(\"{}\", \"{name}\")", test.name).unwrap();
            } else {
                for (j, literal) in test.args.iter().enumerate() {
                    if j > 0 {
                        out.push_str(", ");
                    }
                    self.render_into(literal, scope, 0, out)?;
                }
            }
            out.push_str("), ");
        } else if test.kind != "pattern" {
            self.render_into(test, scope, 0, out)?;
            out.push_str(", ");
        }
        Ok(())
    }

    // Keep ordinary source spellings unless positional lowering or textual
    // substitution would capture an existing wire slot (e.g. `p00000`).
    fn expression_binder(&mut self, name: &str) -> String {
        if self.slots.insert(name.into()) {
            return name.into();
        }
        loop {
            self.next_local += 1;
            let fresh = format!("mwBinder{}", self.next_local);
            if self.slots.insert(fresh.clone()) {
                return fresh;
            }
        }
    }

    fn render_match(&mut self, e: &Expr, scope: &mut Scope<'_>, out: &mut String) -> Result<()> {
        let subject = e.kind == "match";
        // The value form keeps one subject even for a long list of alternatives.
        // The two-arm condition form needs no new wire expression.
        let arms = if subject {
            out.push_str("__mw_match(");
            self.render_into(&e.args[0], scope, 0, out)?;
            &e.args[1..]
        } else {
            out.push_str(if e.args.len() == 4 {
                "choose("
            } else {
                "__mw_when("
            });
            &e.args[..]
        };
        let (pairs, rest) = arms.as_chunks::<2>();
        debug_assert!(rest.is_empty());
        for (i, [test, result]) in pairs.iter().enumerate() {
            if subject || i > 0 {
                out.push_str(", ");
            }
            let binder = test.binder().map(|name| {
                if scope.closed {
                    self.expression_binder(name)
                } else {
                    name.into()
                }
            });
            self.render_test(test, subject, binder.as_deref(), scope, out)?;
            let added = if !subject {
                self.assume(test, scope)?
            } else {
                Vec::new()
            };
            if let Some(slot) = binder {
                scope.bindings.insert(test.binder().unwrap().into(), slot);
            }
            self.render_into(result, scope, 0, out)?;
            if let Some(name) = test.binder() {
                let slot = scope.bindings.remove(name).unwrap();
                if scope.closed {
                    self.slots.remove(&slot);
                }
            }
            for fact in added {
                scope.present.remove(&fact);
            }
        }
        out.push(')');
        Ok(())
    }
}
