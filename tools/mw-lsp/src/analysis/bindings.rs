//! Resolve source identities in the syntactic namespace at a given token.
use super::*;

#[derive(Clone, Copy)]
pub(super) struct Reference {
    pub start: usize,
    pub name: usize,
    pub group: Option<usize>,
    pub role: Role,
}

impl Reference {
    pub fn kinds(self) -> &'static [&'static str] {
        match self.role {
            Role::View => &["view", "query"],
            Role::Component | Role::Owner => &["component"],
            Role::Type => &["enum"],
            Role::Event => &["event"],
            Role::Index => &["index"],
            Role::Hook => &["hook"],
            Role::Primary => &["fn"],
            _ => &[],
        }
    }
}

pub(super) fn path_name(syntax: &SourceAnalysis<'_>, item: &SourceItem, start: usize) -> usize {
    let mut end = start;
    while end + 2 < item.tokens.end
        && syntax.tokens[end + 1].text == "."
        && syntax.tokens[end + 2].kind == TokenKind::Identifier
    {
        end += 2;
    }
    if end + 1 < item.tokens.end && syntax.tokens[end + 1].text == "::" {
        end + 2
    } else {
        start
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
        group: usize,
        kinds: &'static [&'static str],
    ) -> impl Iterator<Item = &'a Symbol> {
        self.packs[group].items.iter().filter(move |s| {
            s.complete
                && s.owner.is_none()
                && kinds.contains(&s.kind)
                && !s.name.starts_with("__mw_")
        })
    }

    // Only dots before `::` belong to a package path. A bare name always
    // refers to package zero, never to an unqualified dependency declaration.
    fn path(&self, start: usize, role: Role) -> Reference {
        let name = path_name(self.syntax, self.item, start);
        if name != start {
            let id: String = self.syntax.tokens[start..name - 1]
                .iter()
                .map(|t| t.text)
                .collect();
            Reference {
                start,
                name,
                group: self.package(&id).filter(|i| *i != 0),
                role,
            }
        } else {
            Reference {
                start,
                name: start,
                group: Some(0),
                role,
            }
        }
    }

    pub(super) fn reference(&self, i: usize) -> Option<Reference> {
        // Empty and trailing-comma lists have no role at the closing token.
        if i == self.at
            && self
                .opens
                .last()
                .is_some_and(|&o| self.has(o, Role::EntityBody))
            && matches!(self.before(i), "{" | "}")
        {
            return Some(self.path(i, Role::Component));
        }
        if i == self.at && self.in_guide() && matches!(self.before(i), "[" | "{" | ",") {
            let open = *self.opens.last()?;
            if open >= 2 && self.before(open) == ":" {
                match (self.text(open - 2), self.text(open)) {
                    ("entry" | "views", "[") => return Some(self.path(i, Role::View)),
                    ("components", "{") => return Some(self.path(i, Role::Component)),
                    _ => {}
                }
            }
        }
        let &(start, role) = self.item.roles.iter().rev().find(|(j, r)| {
            *j <= i
                && matches!(
                    r,
                    Role::Component
                        | Role::View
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

    pub(super) fn global(&self, path: Reference) -> Option<&'a Symbol> {
        unique(
            self.globals(path.group?, path.kinds())
                .filter(|s| s.name == self.text(path.name)),
        )
    }

    fn event(&self) -> Option<&'a Symbol> {
        if self.decl.kind != "on" || self.filter().is_some() {
            return None;
        }
        self.global(self.path(self.item.tokens.start + 1, Role::Event))
    }

    // Only legacy `via` and neighbor `where` start isolated environments.
    // An `exists ... where` shares its outer scope.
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
            .and_then(|&(i, r)| match r {
                Role::EdgeFilter if self.before(i) == "via" => Some(r),
                Role::NodeFilter => Some(r),
                _ => None,
            })
    }

    fn candidate(&self) -> Option<usize> {
        let filter = self.last(self.at, Role::EdgeFilter)?;
        if self.before(filter) != "where"
            || self
                .last(self.at, Role::Statement)
                .is_some_and(|i| i >= filter)
        {
            return None;
        }
        // A filter cannot extend into a sibling argument, arm or guard.
        let mut depth = 0usize;
        for i in filter..self.at {
            match self.text(i) {
                "(" | "{" | "[" | "-[" => depth += 1,
                ")" | "}" | "]" | "]->" => depth = depth.checked_sub(1)?,
                "," | "=>" | "else" | "guard" if depth == 0 => return None,
                ":" if depth == 0
                    && self.in_guide()
                    && self.syntax.tokens[i + 1].kind == TokenKind::String =>
                {
                    return None
                }
                _ => {}
            }
        }
        let name = (self.item.tokens.start..filter)
            .rev()
            .find(|&i| self.text(i) == "-[")?
            + 1;
        (self.text(name) != ":").then_some(name)
    }

    // A collection binds a node after the source (not in the seed). Unlike a
    // graph operator's filter, both the predicate and projection capture locals.
    fn collection_item(&self) -> Option<usize> {
        let start = self.item.roles.iter().rev().find_map(|&(i, role)| {
            (role == Role::Primary
                && i + 2 < self.at
                && matches!(
                    self.text(i),
                    "sum" | "count" | "exists" | "forall" | "min" | "max"
                )
                && matches!(self.text(i + 2), "has" | "in"))
            .then_some(i)
        })?;
        let projects = !matches!(self.text(start), "count" | "exists");
        let mut depth = 0usize;
        let mut active = false;
        let mut projection = false;
        for i in start + 3..self.at {
            match self.text(i) {
                "where" if depth == 0 => active = true,
                "{" if depth == 0 && self.before(i) != "match" && !self.has(i, Role::Body) => {
                    if !projects {
                        return None;
                    }
                    projection = true;
                    active = true;
                    depth += 1;
                }
                "(" | "{" | "[" => depth += 1,
                ")" | "}" | "]" => {
                    depth = depth.checked_sub(1)?;
                    if depth == 0 && projection {
                        return None;
                    }
                }
                "," | "=>" | "else" | "guard" if depth == 0 => return None,
                _ if depth == 0 && self.has(i, Role::Statement) => return None,
                _ => {}
            }
        }
        active.then_some(start + 1)
    }

    // The parser does not mark `.key(name)` as an argument list. Require an
    // arm boundary so a real method or edge endpoint stays a call.
    pub(super) fn variant_pattern(&self, open: usize) -> bool {
        open >= self.item.tokens.start + 3
            && self.text(open) == "("
            && self.syntax.tokens[open - 1].kind == TokenKind::Identifier
            && self.text(open - 2) == "."
            && matches!(self.text(open - 3), "{" | ",")
    }

    fn variant_binding(&self, name: usize) -> bool {
        name > 0
            && self.variant_pattern(name - 1)
            && self.syntax.tokens[name].kind == TokenKind::Identifier
            && self.text(name + 1) == ")"
            && self.text(name + 2) == "=>"
    }

    fn scoped_locals(&self, locals: &mut Vec<Binding<'a>>, start: usize) {
        // Walk from the cursor, not the last statement: that statement may
        // belong to a closed sibling arm. Skip the current initializer.
        let mut closed = 0usize;
        let mut next = self.has(self.at, Role::Statement).then_some(self.at);
        let mut in_arm = true;
        for i in (start..self.at).rev() {
            match self.text(i) {
                ")" | "}" | "]" | "]->" => closed += 1,
                "(" | "{" | "[" | "-[" if closed > 0 => closed -= 1,
                _ if closed > 0 => continue,
                // Only a comma at the arrow's own depth ends its binding.
                "(" | "{" | "[" | "-[" => in_arm = true,
                "," => in_arm = false,
                "=>" if in_arm && i >= 2 && self.variant_binding(i - 2) => {
                    let name = i - 2;
                    locals.push(Cow::Owned(Symbol::local(
                        self.text(name),
                        "",
                        Some(self.syntax.tokens[name].span),
                    )));
                }
                _ if self.has(i, Role::Statement) => {
                    let Some(end) = next.replace(i) else {
                        continue;
                    };
                    let binding = match self.text(i) {
                        "let" => Some((i + 1, "")),
                        ty if self.has(i + 1, Role::Entity) => Some((i + 1, ty)),
                        _ => None,
                    };
                    if let Some((name, ty)) = binding.filter(|(name, _)| *name < end) {
                        locals.push(Cow::Owned(Symbol::local(
                            self.text(name),
                            ty,
                            Some(self.syntax.tokens[name].span),
                        )));
                    }
                }
                _ => {}
            }
        }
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
            let start = self.last(self.at, filter).unwrap();
            let pos = if filter == Role::EdgeFilter {
                start - 1
            } else {
                self.last(self.at, Role::Statement).unwrap() + 1
            };
            locals.push(implicit(name, name, pos));
            self.scoped_locals(&mut locals, start);
            return locals;
        }
        match self.decl.kind {
            _ if self.in_guide() => locals.extend(self.focus().into_iter().map(Cow::Borrowed)),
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
            "value" => {
                // Initialize follows package order, not snapshot order (the
                // edited file is first). Only its earlier statements bind.
                let here = self.syntax.tokens[self.item.tokens.start].span;
                for s in &self.packs[0].items {
                    if s.kind == "value"
                        && s.complete
                        && s.selection
                            .is_some_and(|p| (p.file, p.start) < (here.file, here.start))
                    {
                        locals.push(Cow::Borrowed(s));
                    }
                }
            }
            "query" | "view" | "fn" | "action" => {
                locals.extend(self.decl.children.iter().map(Cow::Borrowed));
                if let Some(owner) = self.last(self.at, Role::Owner) {
                    let mut receiver = implicit("self", self.text(owner), owner);
                    if let Some(component) = self.global(self.path(owner, Role::Owner)) {
                        receiver.to_mut().ty.clone_from(&component.ty);
                    }
                    locals.push(receiver);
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
                    "for" if self.text(stmt + 1) == "node" => node = Some(stmt + 1),
                    "for" => locals.push(implicit(self.text(stmt + 1), "edge", stmt + 1)),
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
        self.scoped_locals(&mut locals, self.item.tokens.start);
        if let Some(i) = self.collection_item() {
            locals.retain(|s| s.name != self.text(i));
            locals.push(implicit(self.text(i), "node", i));
        }
        if let Some(i) = self.candidate() {
            locals.retain(|s| s.name != self.text(i));
            locals.push(implicit(self.text(i), "edge", i));
        }
        locals
    }

    // Resolve a direct edge binding, an edge field, or a declared edge
    // result. Do not infer methods on node/ref or invent a source location.
    pub(super) fn endpoints(&self, at: usize) -> Option<&'static [Symbol]> {
        if self.before(at) != "." {
            return None;
        }
        let receiver = at.checked_sub(2)?;
        let ty = if self.text(receiver) == ")" {
            let open = *open_delimiters(self.syntax, self.item, receiver).last()?;
            if !self.has(open, Role::Arguments) {
                return None;
            }
            let name = open.checked_sub(1)?;
            self.named_call(name)?.ty.clone()
        } else {
            let path = self.reference(receiver)?;
            let name = self.text(receiver);
            if receiver == path.name && path.role == Role::Primary && path.start == path.name {
                unique(self.locals().into_iter().filter(|s| s.name == name))?
                    .ty
                    .clone()
            } else if receiver == path.name + 2 {
                unique(
                    self.members(path)
                        .into_iter()
                        .filter(|s| s.kind == "field" && s.name == name),
                )?
                .ty
                .clone()
            } else {
                return None;
            }
        };
        (ty == "edge").then_some(&symbols::ENDPOINTS[..])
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
        if path.group == Some(0) {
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
        if let Some(endpoints) = self.endpoints(name) {
            return endpoints.iter().find(|s| s.name == self.text(name));
        }
        self.named_call(name)
    }

    fn named_call(&self, name: usize) -> Option<&'a Symbol> {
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
        let path = self.reference(open.checked_sub(1)?)?;
        match path.role {
            Role::Component | Role::Event => self.global(path),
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
                let group = self.package(&self.decl.name)?;
                return self.packs[group]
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
        if self.variant_binding(at) {
            return Some(Cow::Owned(Symbol::local(
                name,
                "",
                Some(self.syntax.tokens[at].span),
            )));
        }
        if self.has(at, Role::Entity) {
            return Some(Cow::Owned(Symbol::local(
                name,
                self.before(at),
                Some(self.syntax.tokens[at].span),
            )));
        }
        if let Some(bindings) = self.guide_bindings() {
            return unique(bindings.into_iter().filter(|s| s.name == name)).map(Cow::Borrowed);
        }
        if self.has(at, Role::RecordKey) {
            let &open = self.opens.last()?;
            if let Some(owner) = self.record(open) {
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
        if let Some(endpoints) = self.endpoints(at) {
            return endpoints.iter().find(|s| s.name == name).map(Cow::Borrowed);
        }
        let path = self.reference(at)?;
        if at < path.name {
            return self.packs[path.group?]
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
