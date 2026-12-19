//! Resolve source identities in the syntactic namespace at a given token.
use super::*;

#[derive(Clone, Copy)]
pub(super) struct Reference {
    pub start: usize,
    pub name: usize,
    pub file: Option<usize>,
    pub role: Role,
}

impl Reference {
    pub fn kinds(self) -> &'static [&'static str] {
        match self.role {
            Role::Component | Role::Owner => &["component"],
            Role::Type => &["enum"],
            Role::Event => &["event"],
            Role::Index => &["index"],
            Role::Hook => &["hook"],
            Role::Primary => &["predicate", "capability"],
            _ => &[],
        }
    }
}

impl<'a> Context<'a> {
    pub(super) fn package(&self, id: &str) -> Option<usize> {
        if id.is_empty() {
            return None;
        }
        unique(
            self.packs
                .iter()
                .enumerate()
                .filter(|(_, p)| p.id == id)
                .map(|(i, _)| i),
        )
    }

    pub(super) fn globals(
        &self,
        file: usize,
        kinds: &'static [&'static str],
    ) -> impl Iterator<Item = &'a Symbol> {
        self.packs[file].items.iter().filter(move |s| {
            s.complete
                && s.owner.is_none()
                && kinds.contains(&s.kind)
                && !s.name.starts_with("__mw_")
        })
    }

    // Only dots before `::` belong to a package path. A bare name always
    // refers to file zero, never to an unqualified dependency declaration.
    fn path(&self, start: usize, role: Role) -> Reference {
        let mut end = start;
        while end + 2 < self.item.tokens.end
            && self.text(end + 1) == "."
            && self.syntax.tokens[end + 2].kind == TokenKind::Identifier
        {
            end += 2;
        }
        if end + 1 < self.item.tokens.end && self.text(end + 1) == "::" {
            let id: String = self.syntax.tokens[start..=end]
                .iter()
                .map(|t| t.text)
                .collect();
            Reference {
                start,
                name: end + 2,
                file: self.package(&id).filter(|i| *i != 0),
                role,
            }
        } else {
            Reference {
                start,
                name: start,
                file: Some(0),
                role,
            }
        }
    }

    pub(super) fn reference(&self, i: usize) -> Option<Reference> {
        let &(start, role) = self.item.roles.iter().rev().find(|(j, r)| {
            *j <= i
                && matches!(
                    r,
                    Role::Component
                        | Role::Owner
                        | Role::Primary
                        | Role::Type
                        | Role::Event
                        | Role::Index
                        | Role::Hook
                )
        })?;
        let path = self.path(start, role);
        (i <= path.name || (i == path.name + 2 && self.text(i - 1) == ".")).then_some(path)
    }

    fn global(&self, path: Reference) -> Option<&'a Symbol> {
        unique(
            self.globals(path.file?, path.kinds())
                .filter(|s| s.name == self.text(path.name)),
        )
    }

    fn event(&self) -> Option<&'a Symbol> {
        if self.decl.kind != "on" || self.filter().is_some() {
            return None;
        }
        self.global(self.path(self.item.tokens.start + 1, Role::Event))
    }

    fn filter(&self) -> Option<Role> {
        self.item
            .roles
            .iter()
            .rev()
            .find(|(i, r)| {
                *i <= self.at
                    && matches!(
                        r,
                        Role::EdgeFilter | Role::NodeFilter | Role::Statement | Role::LoopBody
                    )
            })
            .and_then(|(_, r)| matches!(r, Role::EdgeFilter | Role::NodeFilter).then_some(*r))
    }

    pub(super) fn locals(&self) -> Vec<Binding<'a>> {
        let mut locals = Vec::new();
        let implicit = |name: &str, ty: &str, i: usize| {
            Cow::Owned(Symbol::local(name, ty, Some(self.syntax.tokens[i].span)))
        };
        // A graph filter has a fresh environment. In particular it cannot
        // capture action parameters, event, or an enclosing loop's node.
        if let Some(filter) = self.filter() {
            let name = if filter == Role::EdgeFilter {
                "edge"
            } else {
                "node"
            };
            let pos = if filter == Role::EdgeFilter {
                self.last(self.at, filter).unwrap() - 1
            } else {
                self.last(self.at, Role::Statement).unwrap() + 1
            };
            return vec![implicit(name, name, pos)];
        }
        match self.decl.kind {
            "index" => {
                if let Some(target) = self
                    .last(self.at, Role::Component)
                    .and_then(|i| self.global(self.path(i, Role::Component)))
                {
                    locals.extend(target.children.iter().map(Cow::Borrowed));
                }
            }
            "on" => {
                if let Some(event) = self.event() {
                    locals.push(implicit("event", &event.name, self.item.tokens.start + 1));
                }
            }
            "capability" => locals.push(implicit("self", "ref", self.item.tokens.start + 1)),
            "predicate" | "query" | "view" | "fn" | "property" | "action" => {
                locals.extend(self.decl.children.iter().map(Cow::Borrowed));
                if let Some(owner) = self.last(self.at, Role::Owner) {
                    locals.push(implicit("self", self.text(owner), owner));
                }
                if let Some(project) = self.last(self.at, Role::Project) {
                    if let Some(index) = self.last(project, Role::Index) {
                        locals.push(implicit("node", "node", index - 1));
                    }
                }
            }
            _ => {}
        }
        let mut node = None;
        let mut step = None;
        for &open in &self.opens {
            if !self.has(open, Role::LoopBody) {
                continue;
            }
            if let Some(stmt) = self.last(open, Role::Statement) {
                match self.text(stmt) {
                    "for" => node = Some(stmt + 1),
                    "step" => step = Some(stmt),
                    _ => {}
                }
            }
        }
        if let Some(i) = node {
            locals.push(implicit("node", "node", i));
        }
        if let Some(i) = step {
            for (name, ty) in [("start", "int"), ("end", "int"), ("checkpoint", "bool")] {
                locals.push(implicit(name, ty, i));
            }
        }
        locals
    }

    pub(super) fn members(&self, path: Reference) -> Vec<&'a Symbol> {
        if path.role == Role::Primary && self.text(path.start) == "event" {
            return self
                .event()
                .map_or_else(Vec::new, |event| event.children.iter().collect());
        }
        if path.role != Role::Component || !matches!(self.before(path.start), ":" | "field") {
            return vec![];
        }
        let Some(comp) = self.global(path) else {
            return vec![];
        };
        let mut members: Vec<_> = comp.children.iter().collect();
        if comp.file == 0 {
            members.extend(
                self.packs[0]
                    .items
                    .iter()
                    .filter(|s| s.complete && s.owner.as_ref() == Some(&comp.name)),
            );
        }
        // A chain may read several components before reaching its final
        // write/call target. Arguments and the RHS remain read expressions.
        let member = path.name + 2;
        let op = self
            .last(path.start, Role::Statement)
            .filter(|&i| {
                self.text(member + 1) != ":"
                    && self
                        .last(path.start, Role::TargetEnd)
                        .is_none_or(|end| end <= i)
                    && !self
                        .opens
                        .iter()
                        .any(|&j| i < j && j < path.start && self.text(j) == "(")
            })
            .map(|i| self.text(i));
        let mut counts = std::collections::BTreeMap::new();
        for m in &members {
            *counts.entry(&m.name).or_insert(0) += 1;
        }
        members
            .into_iter()
            .filter(|m| {
                counts[&m.name] == 1
                    && !m.name.starts_with("__mw_")
                    && match op {
                        Some("call") => m.kind == "action",
                        Some("set" | "step") => m.kind == "field",
                        _ if self.before(path.start) == "field" => m.kind == "field",
                        _ => m.kind != "action",
                    }
            })
            .collect()
    }

    pub(super) fn callable(&self, open: usize) -> Option<&'a Symbol> {
        let name = open.checked_sub(1)?;
        let path = self.reference(name)?;
        if name == path.name && path.role == Role::Primary {
            return self.global(path);
        }
        unique(
            self.members(path)
                .into_iter()
                .filter(|s| matches!(s.kind, "action" | "fn") && s.name == self.text(name)),
        )
    }

    pub(super) fn record(&self, open: usize) -> Option<&'a Symbol> {
        let stmt = self.last(open, Role::Statement)?;
        let path = self.reference(open.checked_sub(1)?)?;
        match (self.text(stmt), path.role) {
            ("patch", Role::Component) | ("emit", Role::Event) => self.global(path),
            _ => None,
        }
    }

    pub(super) fn resolve(&self) -> Option<Binding<'a>> {
        let at = self.at;
        let name = self.text(at);
        let pos = self.syntax.tokens[at].span.start;
        let selected = |s: &Symbol| s.selection.is_some_and(|r| r.start <= pos && pos < r.end);
        if selected(self.decl) && !matches!(self.decl.kind, "on" | "extend") {
            if self.decl.kind == "use" {
                let file = self.package(&self.decl.name)?;
                return self.packs[file]
                    .items
                    .iter()
                    .find(|s| s.kind == "pack")
                    .map(Cow::Borrowed);
            }
            return Some(Cow::Borrowed(self.decl));
        }
        if let Some(child) = self.decl.children.iter().find(|p| selected(p)) {
            return Some(Cow::Borrowed(child));
        }
        if self.has(at, Role::ArgumentLabel) || self.has(at, Role::RecordKey) {
            let &open = self.opens.last()?;
            let owner = if self.has(at, Role::ArgumentLabel) {
                self.callable(open)
            } else {
                self.record(open)
            };
            if let Some(owner) = owner {
                return unique(owner.children.iter().filter(|p| p.name == name)).map(Cow::Borrowed);
            }
            if self.text(at + 1) != ":" {
                return unique(self.locals().into_iter().filter(|s| s.name == name));
            }
            return None;
        }
        if self.has(at, Role::OrderField) {
            return unique(self.locals().into_iter().filter(|s| s.name == name));
        }
        let path = self.reference(at)?;
        if at < path.name {
            return self.packs[path.file?]
                .items
                .iter()
                .find(|s| s.kind == "pack")
                .map(Cow::Borrowed);
        }
        if at > path.name {
            return unique(self.members(path).into_iter().filter(|s| s.name == name))
                .map(Cow::Borrowed);
        }
        if path.role == Role::Primary && self.text(at + 1) != "(" {
            return unique(self.locals().into_iter().filter(|s| s.name == name));
        }
        self.global(path).map(Cow::Borrowed)
    }
}
