//! Editor scopes for guide metadata. Only the front end parses expressions,
//! qualified references and types; guide keywords remain legal identifiers.
use super::*;
use std::ops::Range;

// Include the closing brace (or the recovery cursor), but not the following
// statement. In particular, `guide` in an ordinary record is not a block.
pub(super) fn block(syntax: &SourceAnalysis<'_>, item: &SourceItem) -> Option<Range<usize>> {
    let tokens = &syntax.tokens;
    let start = item.tokens.start;
    let keyword = match tokens[start].text {
        "guide" => start,
        "action" | "view" | "query" => item.roles.iter().find(|(_, r)| *r == Role::Body)?.0 + 1,
        _ => return None,
    };
    let open = keyword + 1;
    if open >= item.tokens.end || tokens[keyword].text != "guide" || tokens[open].text != "{" {
        return None;
    }
    let mut depth = 0;
    for (i, token) in tokens[..item.tokens.end].iter().enumerate().skip(open) {
        match token.text {
            "{" => depth += 1,
            "}" => {
                depth -= 1;
                if depth == 0 {
                    return Some(open..i + 1);
                }
            }
            _ => {}
        }
    }
    Some(open..item.tokens.end + 1)
}

impl<'a> Context<'a> {
    pub(super) fn in_guide(&self) -> bool {
        self.guide.as_ref().is_some_and(|g| g.contains(&self.at))
    }

    pub(super) fn focus(&self) -> Vec<&'a Symbol> {
        let mut focus = Vec::new();
        let mut local = std::collections::BTreeSet::new();
        for (group, variable) in self.packs.iter().enumerate().flat_map(|(group, p)| {
            p.items
                .iter()
                .filter(|s| s.kind == "guide" && (s.complete || s.file == 0))
                .flat_map(move |s| s.children.iter().map(move |child| (group, child)))
        }) {
            // A root may override a dependency. Do not break ties between
            // dependencies by file order: normal unique resolution still applies.
            if group == 0 {
                local.insert(&variable.name);
            } else if local.contains(&variable.name) {
                continue;
            }
            focus.push(variable);
        }
        focus
    }

    // Keys of bind/params refer to operation parameters, while bind values
    // refer to the merged focus. Component documentation names stored fields,
    // never similarly named methods or values from an expression scope.
    pub(super) fn guide_bindings(&self) -> Option<Vec<&'a Symbol>> {
        let guide = self.guide.as_ref()?;
        let &open = self.opens.last()?;
        if !self.in_guide() || open <= guide.start || self.before(open) != ":" {
            return None;
        }
        let key = self.text(open - 2);
        let prev = self.before(self.at);
        if key == "bind" && prev == ":" {
            return Some(self.focus());
        }
        if !matches!(prev, "{" | ",") {
            return None;
        }
        match (self.decl.kind, key) {
            ("action" | "view" | "query", "params" | "bind") => {
                Some(self.decl.children.iter().collect())
            }
            ("guide", "fields") => {
                let [_, _, spec, _] = self.opens.as_slice() else {
                    return None;
                };
                let comp = self.global(self.reference(spec - 2)?)?;
                Some(comp.children.iter().collect())
            }
            _ => None,
        }
    }
}

pub const TOKEN_TYPES: [&str; 4] = ["keyword", "type", "function", "variable"];

// Overlay parser-confirmed guide and entity references on lexical colouring.
// LSP deltas count UTF-16 code units from the previous token start.
pub(super) fn semantic_tokens(source: &str, syntax: &SourceAnalysis<'_>) -> Value {
    let mut data = Vec::new();
    let mut previous = 0;
    let mut emit = |index: usize, kind: usize| {
        let token = syntax.tokens[index];
        if token.kind != TokenKind::Identifier {
            return;
        }
        let gap = &source[previous..token.span.start];
        let lines = gap.matches('\n').count();
        let column = gap.rsplit('\n').next().unwrap().encode_utf16().count();
        data.extend([lines, column, token.text.encode_utf16().count(), kind, 0]);
        previous = token.span.start;
    };
    for item in &syntax.items {
        let guide = block(syntax, item);
        if let Some(guide) = &guide {
            emit(guide.start - 1, 0);
        }
        let mut entity = false;
        for &(i, role) in &item.roles {
            if i >= item.tokens.end {
                break;
            }
            match role {
                Role::Statement => entity = false,
                Role::Entity => {
                    entity = true;
                    emit(i, 3);
                }
                _ if !entity && !guide.as_ref().is_some_and(|g| g.contains(&i)) => continue,
                Role::View | Role::Component => {
                    let name = bindings::path_name(syntax, item, i);
                    if name < item.tokens.end {
                        emit(name, if role == Role::Component { 1 } else { 2 });
                    }
                }
                Role::Arguments => emit(i - 1, 2),
                _ => {}
            }
        }
    }
    json!({"data":data})
}
