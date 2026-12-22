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
    fn declarations(&mut self, pack: &Pack) {
        if !pack.items.iter().any(|s| s.kind == "guide" && s.complete) {
            self.keywords(&["guide"]);
        }
        self.keywords(&[
            "component",
            "facet",
            "enum",
            "open",
            "extend",
            "event",
            "index",
            "action",
            "node",
            "edge",
            "fn",
            "on",
            "query",
            "view",
            "hook",
        ]);
    }
    fn symbol(&mut self, s: &Symbol, qualify: Option<&str>) {
        let label = qualify.map_or_else(|| s.name.clone(), |id| format!("{id}::{}", s.name));
        let kind = match s.kind {
            "component" => 7,
            "field" => 5,
            "enum" => 13,
            "event" => 23,
            "value" | "parameter" => 6,
            "action" | "fn" if s.owner.is_some() => 2,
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

// An empty member need not have a SourceItem yet.
pub(super) fn member_start(
    source: &str,
    pack: &Pack,
    offset: usize,
    token: Option<mw::Span>,
) -> Value {
    let (start, end) = token.map_or((offset, offset), |s| (s.start, s.end));
    let mut out = Suggestions {
        prefix: &source[start..offset],
        replace: range(source, start, end),
        next: "",
        items: vec![],
    };
    out.declarations(pack);
    Value::Array(out.items)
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
            if !self.member && matches!(self.decl.kind, "pack" | "use") {
                out.keywords(&["use"]);
            }
            out.declarations(&self.packs[0]);
            return;
        }
        if let Some(&open) = self.opens.last() {
            if let Some(bindings) = self.guide_bindings() {
                for symbol in bindings {
                    out.symbol(symbol, None);
                }
                return;
            }
            if (at == open + 1 || prev == ",") && self.labels(open, out) {
                return;
            }
            if self.text(open) == "{"
                && !self.has(open, Role::Record)
                && !self.has(open, Role::EntityBody)
                && !self.has(open, Role::Body)
                && !self.has(open, Role::LoopBody)
                && !self.has(open, Role::Primary)
                && self.before(open) != "=>"
                && (at == open + 1 || prev == ",")
            {
                if let Some((_, role)) = self.item.roles.iter().rev().find(|&&(i, role)| {
                    i < open
                        && matches!(role, Role::Primary | Role::Statement)
                        && self.text(i) == "match"
                }) {
                    let insert = if *role == Role::Statement {
                        "_ => { $0 }"
                    } else {
                        "_ => ${1:结果}"
                    };
                    out.add("_", 14, "默认分支", insert, true);
                }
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
        if let Some(endpoints) = self.endpoints(at) {
            for endpoint in endpoints {
                out.symbol(endpoint, None);
            }
            return;
        }
        if let Some(path) = self.reference(at) {
            let kinds = path.kinds();
            if at == path.name + 2 {
                for m in self.members(path) {
                    out.symbol(m, None);
                }
                // While typing `std.inve…` the qualifier has no `::` yet.
                // Only offer package suffixes known to the visible closure,
                // never infer that a bare dependency name is a local symbol.
                if out.items.is_empty() && path.start == path.name && path.role != Role::Owner {
                    let prefix = format!("{}.", self.text(path.start));
                    for (group, p) in self.packs.iter().enumerate().skip(1) {
                        if let Some(tail) = p.id.strip_prefix(&prefix) {
                            if self.package(&p.id) == Some(group) {
                                for s in self.globals(group, kinds) {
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
                    out.keywords(&["node", "edge", "ref", "int", "float", "bool", "str"]);
                    if !self.in_guide() {
                        out.keywords(&["decimal", "rational"]);
                    }
                }
                for (group, p) in self.packs.iter().enumerate() {
                    if path.start != path.name {
                        if path.group != Some(group) {
                            continue;
                        }
                    } else if group != 0
                        && (path.role == Role::Owner || self.package(&p.id) != Some(group))
                    {
                        continue;
                    }
                    let qualify = (group != 0 && path.start == path.name).then_some(p.id.as_str());
                    for s in self.globals(group, kinds) {
                        out.symbol(s, qualify);
                    }
                }
                return;
            }
        }
        if self.entity_keywords(out) {
            return;
        }
        // `exists` without a filter is already a complete expression.
        if self.after_exists_target() {
            out.keywords(&["where"]);
        }
        // An empty list often has no parser item at the closing delimiter.
        if let Some(&open) = self.opens.last() {
            if self.has(open, Role::Arguments) && (at == open + 1 || prev == ",") {
                self.values(out);
                for (group, p) in self.packs.iter().enumerate() {
                    if group == 0 || self.package(&p.id) == Some(group) {
                        for s in self.globals(group, &["fn"]) {
                            out.symbol(s, (group != 0).then_some(p.id.as_str()));
                        }
                    }
                }
                return;
            }
            if self.in_guide() {
                self.guide_keywords(open, out);
                return;
            }
            // A record-valued expression after `=>` is a primary, not a block.
            if self.text(open) == "{"
                && (self.has(open, Role::Body)
                    || self.has(open, Role::LoopBody)
                    || (self.before(open) == "=>" && !self.has(open, Role::Primary)))
            {
                let first = at == open + 1;
                let after_guide = self.guide.as_ref().is_some_and(|g| g.end == at);
                if first
                    && self.has(open, Role::Body)
                    && self.decl.owner.is_none()
                    && matches!(self.decl.kind, "action" | "query" | "view")
                {
                    out.keywords(&["guide"]);
                }
                match self.decl.kind {
                    "action" | "on" => {
                        if at > open + 1 && self.statement_keywords(out) {
                            return;
                        }
                        if self.decl.kind == "action"
                            && self.last(at.saturating_sub(1), Role::Statement).is_none()
                        {
                            out.keywords(&["guard"]);
                            if !first && !after_guide && self.before(at - 1) != "else" {
                                out.add("else", 14, "守卫拒绝原因", "else \"${1:拒绝原因}\"", true);
                            }
                        }
                        out.keywords(&[
                            "check", "set", "patch", "call", "emit", "deliver", "barrier", "yield",
                            "for", "step", "match", "claim", "transfer", "let", "node", "edge",
                        ]);
                    }
                    "query" | "view" => {
                        if first || after_guide {
                            out.keywords(&["first", "scan"]);
                        }
                        out.keywords(&["project"]);
                    }
                    "fn" => out.keywords(&["return"]),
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
            ("fn", ")") => out.keywords(&["on", "->"]),
            ("component" | "index", _) => out.keywords(&["on"]),
            _ => {}
        }
    }

    fn guide_keywords(&self, open: usize, out: &mut Suggestions<'_>) {
        let guide = self.guide.as_ref().unwrap();
        let prev = self.before(self.at);
        if open == guide.start {
            if prev == ":" {
                if matches!(self.before(self.at - 1), "confirm" | "hide_empty") {
                    out.keywords(&["true", "false"]);
                }
                return;
            }
            match self.decl.kind {
                "guide" => {
                    if prev == "note" {
                        out.keywords(&["when"]);
                    } else {
                        out.keywords(&[
                            "title",
                            "role",
                            "focus",
                            "rules",
                            "entry",
                            "lenses",
                            "components",
                            "note",
                        ]);
                    }
                }
                _ => {
                    out.keywords(&["alias", "label", "summary", "when", "bind", "params"]);
                    if self.decl.kind == "action" {
                        out.keywords(&["when_blocked", "after", "confirm", "lens"]);
                    } else {
                        out.keywords(&["hide_empty", "fields"]);
                    }
                }
            }
        } else if self.decl.kind == "guide" && self.text(open) == "{" {
            match self.opens.as_slice() {
                [_, _] if self.text(open - 2) == "focus" && !matches!(prev, "{" | ",") => {
                    out.keywords(&["default", "from"]);
                }
                [_, map, _] if self.text(map - 2) == "lenses" => {
                    out.keywords(&["label", "summary", "when", "views"]);
                }
                [_, map, _] if self.text(map - 2) == "components" => {
                    out.keywords(&["label", "summary", "fields"]);
                }
                _ => {}
            }
        }
    }

    fn after_exists_target(&self) -> bool {
        let mut target = false;
        for i in (self.item.tokens.start..self.at).rev() {
            match self.text(i) {
                "]->" => target = true,
                "exists" if self.has(i, Role::Primary) => return target,
                "where" | "guard" | "else" | "=>" | "{" | "}" => break,
                _ if self.has(i, Role::Statement) => break,
                _ => {}
            }
        }
        false
    }

    // Top-level entities and statements share the same header. Let normal
    // expression completion handle endpoints, IDs and nested argument lists.
    fn entity_keywords(&self, out: &mut Suggestions<'_>) -> bool {
        let at = self.at;
        let Some(name) = self.last(at, Role::Entity) else {
            return false;
        };
        if self
            .last(at - 1, Role::EntityBody)
            .is_some_and(|o| o > name)
            || self.opens.last().is_some_and(|&o| o > name)
        {
            return false;
        }
        // Separators can also be legal identifiers, e.g. event.to or id().
        let seen = |word| {
            (name + 1..at).any(|i| {
                self.text(i) == word
                    && !self.has(i, Role::Primary)
                    && !self.has(i, Role::Component)
                    && !matches!(self.before(i), "." | "::" | "-[")
            })
        };
        if at == name {
            return true;
        }
        if self.before(name) == "edge" && !seen("to") {
            out.keywords(if at == name + 1 { &["from"] } else { &["to"] });
        } else if !seen("id") {
            out.keywords(&["id"]);
        }
        true
    }

    fn statement_keywords(&self, out: &mut Suggestions<'_>) -> bool {
        let at = self.at;
        let Some(stmt) = self.last(at - 1, Role::Statement) else {
            return false;
        };
        if self.has(at, Role::Statement) || self.before(at) == "}" {
            return false;
        }
        let words: &[&str] = match self.text(stmt) {
            "for" if at == stmt + 2 => &["in"],
            "for" if self.before(at - 1) == "scan" => &["limit"],
            "for"
                if self
                    .last(at, Role::Component)
                    .is_some_and(|i| i > stmt && matches!(self.before(i), "->" | "<-" | "<->")) =>
            {
                &["scan"]
            }
            "for" if at > stmt + 3 => &["->", "<-"],
            "let" if at == stmt + 2 => &["="],
            _ => return false,
        };
        out.keywords(words);
        true
    }

    fn values(&self, out: &mut Suggestions<'_>) {
        for local in self.locals() {
            out.symbol(&local, None);
        }
        if self.at >= 3
            && self.before(self.at) == "="
            && self.text(self.at - 3) == "let"
            && self.has(self.at - 3, Role::Statement)
        {
            out.keywords(&["random"]);
        }
        if !matches!(self.before(self.at), "call" | "set" | "patch" | "step") {
            out.keywords(&[
                "true",
                "false",
                "null",
                "not",
                "match",
                "exists",
                "forall",
                "count",
                "sum",
                "min",
                "max",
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
                "float",
                "str",
                "rational",
            ]);
        }
    }

    fn labels(&self, open: usize, out: &mut Suggestions<'_>) -> bool {
        if !self.has(open, Role::Record) {
            return false;
        }
        let Some(owner) = self.record(open) else {
            return false;
        };
        let filled: BTreeSet<_> = self
            .slots(open)
            .into_iter()
            .filter(|&i| i != self.at)
            .map(|i| self.text(i))
            .collect();
        let locals = self.locals();
        for p in &owner.children {
            if filled.contains(p.name.as_str()) {
                continue;
            }
            let insert = if out.next == ":" || locals.iter().any(|s| s.name == p.name) {
                p.name.clone()
            } else {
                format!("{}: ", p.name)
            };
            out.add(&p.name, 5, &p.signature, &insert, false);
        }
        true
    }
}
