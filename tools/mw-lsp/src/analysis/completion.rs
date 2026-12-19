use super::*;
use std::collections::BTreeSet;

struct Suggestions<'a> {
    prefix: &'a str,
    replace: Value,
    next: &'a str,
    items: Vec<Value>,
}

impl Suggestions<'_> {
    fn add(&mut self, label: &str, kind: u8, detail: &str, insert: &str, snippet: bool) {
        if !label.starts_with(self.prefix) {
            return;
        }
        self.items.push(json!({"label":label,"kind":kind,"detail":detail,
            "textEdit":{"range":self.replace,"newText":insert},"insertTextFormat":if snippet {2} else {1}}));
    }
    fn keywords(&mut self, words: &[&str]) {
        for word in words {
            self.add(word, 14, word, word, false);
        }
    }
    fn symbol(&mut self, s: &Symbol, qualify: Option<&str>) {
        let label = qualify.map_or_else(|| s.name.clone(), |id| format!("{id}::{}", s.name));
        let kind = match s.kind {
            "component" => 7,
            "field" => 5,
            "enum" => 13,
            "event" => 23,
            "value" | "parameter" => 6,
            "action" | "fn" => 2,
            "property" => 10,
            _ => 3,
        };
        if matches!(s.kind, "action" | "fn") && self.next != "(" {
            let args = s
                .children
                .iter()
                .enumerate()
                .map(|(i, p)| format!("${{{}:{}}}", i + 1, p.name))
                .collect::<Vec<_>>()
                .join(", ");
            self.add(
                &label,
                kind,
                &s.signature,
                &format!("{label}({args})"),
                true,
            );
        } else {
            self.add(&label, kind, &s.signature, &label, false);
        }
    }
}

impl Context<'_> {
    pub(super) fn complete(&self, offset: usize) -> Value {
        let t = self.syntax.tokens[self.at];
        let (start, end) = if self.editing {
            (t.span.start, t.span.end)
        } else {
            (offset, offset)
        };
        let source = self.packs[0].source;
        let mut out = Suggestions {
            prefix: &source[start..offset],
            replace: range(source, start, end),
            next: self.text(self.at + usize::from(self.editing)),
            items: vec![],
        };
        self.suggest(&mut out);
        Value::Array(out.items)
    }

    fn suggest(&self, out: &mut Suggestions<'_>) {
        let at = self.at;
        let prev = self.before(at);
        if at == 0 {
            out.keywords(&["pack"]);
            return;
        }
        if at == self.item.tokens.start || (at >= self.item.tokens.end && self.item.complete) {
            if matches!(self.decl.kind, "pack" | "use") {
                out.keywords(&["use"]);
            }
            out.keywords(&[
                "component",
                "facet",
                "enum",
                "open",
                "extend",
                "event",
                "index",
                "predicate",
                "capability",
                "action",
                "fn",
                "property",
                "on",
                "query",
                "view",
                "hook",
            ]);
            return;
        }
        if let Some(&open) = self.opens.last() {
            if (at == open + 1 || prev == ",") && self.labels(open, out) {
                return;
            }
        }
        if self.has(at, Role::OrderField)
            || (self.decl.kind == "index"
                && matches!(prev, "(" | ",")
                && self.opens.last().is_some_and(|&o| self.before(o) == "by"))
        {
            for s in self.locals() {
                out.symbol(&s, None);
            }
            out.keywords(&["entity_id"]);
            return;
        }
        if let Some(path) = self.reference(at) {
            if at == path.name + 2 {
                for m in self.members(path) {
                    out.symbol(m, None);
                }
                // While typing `std.inve…` the qualifier has no `::` yet.
                // Only offer package suffixes known to the visible closure,
                // never infer that a bare dependency name is a local symbol.
                if out.items.is_empty() && path.start == path.name && path.role != Role::Owner {
                    let prefix = format!("{}.", self.text(path.start));
                    for (file, p) in self.packs.iter().enumerate().skip(1) {
                        if let Some(tail) = p.id.strip_prefix(&prefix) {
                            if self.package(&p.id) == Some(file) {
                                for s in self.globals(file, path.kinds()) {
                                    out.symbol(s, Some(tail));
                                }
                            }
                        }
                    }
                }
                return;
            }
            if at == path.name {
                if path.role == Role::Primary && path.start == path.name {
                    self.values(out);
                    if matches!(prev, "call" | "set" | "patch" | "step")
                        && self.has(at - 1, Role::Statement)
                    {
                        return;
                    }
                }
                if path.role == Role::Type && path.start == path.name && self.decl.kind != "extend"
                {
                    out.keywords(&[
                        "node", "edge", "ref", "int", "bool", "str", "decimal", "rational",
                    ]);
                }
                for (file, p) in self.packs.iter().enumerate() {
                    if path.start != path.name {
                        if path.file != Some(file) {
                            continue;
                        }
                    } else if file != 0
                        && (path.role == Role::Owner || self.package(&p.id) != Some(file))
                    {
                        continue;
                    }
                    let qualify = (file != 0 && path.start == path.name).then_some(p.id.as_str());
                    for s in self.globals(file, path.kinds()) {
                        out.symbol(s, qualify);
                    }
                }
                return;
            }
        }
        // An empty list often has no parser item at the closing delimiter.
        if let Some(&open) = self.opens.last() {
            if self.has(open, Role::Arguments) && (at == open + 1 || prev == ",") {
                self.values(out);
                return;
            }
            if self.text(open) == "{"
                && (self.has(open, Role::Body) || self.has(open, Role::LoopBody))
            {
                match self.decl.kind {
                    "action" | "on" => {
                        if self.decl.kind == "action"
                            && self.last(at.saturating_sub(1), Role::Statement).is_none()
                        {
                            out.keywords(&["guard"]);
                        }
                        out.keywords(&[
                            "check", "set", "patch", "call", "emit", "deliver", "barrier", "yield",
                            "for", "step", "claim", "transfer",
                        ]);
                    }
                    "query" | "view" => {
                        if open + 1 == at {
                            out.keywords(&["first", "scan"]);
                        }
                        out.keywords(&["project"]);
                    }
                    "fn" | "property" => out.keywords(&["return"]),
                    _ => {}
                }
                return;
            }
        }
        match (self.decl.kind, prev) {
            ("component", "on") => out.keywords(&["node", "edge", "any"]),
            ("action", "requires") => out.keywords(&[
                "read",
                "write",
                "approve",
                "author",
                "export",
                "system_sync",
            ]),
            ("component", "node" | "edge" | "any") => out.keywords(&["indexed", "requires"]),
            ("facet", _) => out.keywords(&["ordinary", "privileged"]),
            ("action", ")") => out.keywords(&["on", "requires"]),
            ("property" | "fn" | "component" | "index", _) => out.keywords(&["on"]),
            _ => {}
        }
    }

    fn values(&self, out: &mut Suggestions<'_>) {
        for local in self.locals() {
            out.symbol(&local, None);
        }
        if !matches!(self.before(self.at), "call" | "set" | "patch" | "step") {
            out.keywords(&[
                "true",
                "false",
                "null",
                "not",
                "choose",
                "clamp",
                "abs",
                "len",
                "contains",
                "starts_with",
                "merge_rank_rrf",
                "coalesce",
                "min_non_null",
                "max_non_null",
                "decimal",
                "rational",
            ]);
        }
    }

    fn labels(&self, open: usize, out: &mut Suggestions<'_>) -> bool {
        let named = self.has(open, Role::Arguments);
        let owner = if named {
            self.callable(open).filter(|s| s.kind == "predicate")
        } else if self.has(open, Role::Record) {
            self.record(open)
        } else {
            None
        };
        let Some(owner) = owner else { return false };
        let filled: BTreeSet<_> = self
            .slots(open)
            .into_iter()
            .filter(|&i| {
                i != self.at
                    && (!named || self.has(i, Role::ArgumentLabel) || self.text(i + 1) == ":")
            })
            .map(|i| self.text(i))
            .collect();
        let locals = self.locals();
        for p in &owner.children {
            if filled.contains(p.name.as_str()) {
                continue;
            }
            let label = if named {
                format!("{}:", p.name)
            } else {
                p.name.clone()
            };
            let insert = if out.next == ":" || (!named && locals.iter().any(|s| s.name == p.name)) {
                p.name.clone()
            } else {
                format!("{}: ", p.name)
            };
            out.add(&label, 5, &p.signature, &insert, false);
        }
        true
    }
}
