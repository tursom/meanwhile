//! Resolve local component members and lower MW to ordinary blueprint/2 JSON.
use super::ir::*;
use super::{builtin, precedence, Diagnostic, Document, ExternalCall, Span};
use serde_json::{json, Map, Value};
use std::collections::{BTreeMap, BTreeSet};

mod body;
mod expr;
#[cfg(test)]
mod tests;

type Result<T, E = Diagnostic> = std::result::Result<T, E>;

#[derive(Default)]
struct Scope<'a> {
    // Only stable slots and literals may be substituted across statements.
    bindings: Option<&'a BTreeMap<String, String>>,
    present: BTreeSet<(String, String)>,
    permission: Option<&'a str>,
    node: bool,
    step: bool,
}

struct Symbol<'a> {
    member: &'a Member,
    name: String,
    checked_by_read: bool,
}

struct Lower<'a> {
    doc: Document,
    predicates: BTreeMap<&'a str, &'a Map<String, Value>>,
    capabilities: BTreeSet<&'a str>,
    symbols: BTreeMap<String, Symbol<'a>>,
    checked: BTreeSet<String>,
    calls: Vec<String>,
    remaining: usize,
    output: usize,
    metadata: usize,
}

const SECTIONS: [&str; 7] = [
    "capabilities",
    "predicates",
    "indexes",
    "actions",
    "queries",
    "views",
    "reactions",
];

pub(super) fn lower(parsed: Parsed) -> Result<Document, Diagnostic> {
    let mut lower = Lower {
        doc: Document {
            doc: parsed.header,
            locations: parsed.locations,
            external_calls: Vec::new(),
            validation_actions: BTreeMap::new(),
        },
        predicates: BTreeMap::new(),
        capabilities: BTreeSet::new(),
        symbols: BTreeMap::new(),
        checked: BTreeSet::new(),
        calls: Vec::new(),
        remaining: 200_000,
        output: 8 << 20,
        metadata: 64 << 20,
    };
    // Make the entire local namespace visible before rendering any expressions.
    for d in &parsed.declarations {
        match d.section.as_str() {
            "predicates" => {
                let params = json_value(&d.spec["params"]).as_object().unwrap();
                lower.predicates.insert(&d.name, params);
            }
            "capabilities" => {
                lower.capabilities.insert(&d.name);
            }
            section if !SECTIONS.contains(&section) => lower.declaration(d)?,
            _ => {}
        }
    }
    for section in ["predicates", "capabilities"] {
        for d in parsed.declarations.iter().filter(|d| d.section == section) {
            let name = &d.name;
            if name.starts_with("__mw_") || builtin(name) || matches!(name.as_str(), "get" | "has")
            {
                return Err(lower
                    .doc
                    .locate(&format!("{section}.{name}"))
                    .error(format!("reserved function name {name}")));
            }
        }
    }
    lower.declare_members(&parsed.members)?;
    for section in SECTIONS {
        for d in parsed.declarations.iter().filter(|d| d.section == section) {
            lower.declaration(d)?;
        }
    }
    for m in &parsed.members {
        if m.kind == "action" && !lower.checked.contains(&member_key(m)) {
            lower.validate_action(m)?;
        }
    }
    Ok(lower.doc)
}

// These shapes are fixed by the parser, not inferred from the contents of JSON.
fn json_value(node: &Node) -> &Value {
    let Node::Json(value) = node else {
        unreachable!()
    };
    value
}

fn text(node: &Node) -> &str {
    json_value(node).as_str().unwrap()
}

fn expression(node: &Node) -> &Expr {
    let Node::Expr(e) = node else { unreachable!() };
    e
}

fn guards(spec: &Object) -> &[Node] {
    match spec.get("guards") {
        Some(Node::List(list)) => list,
        _ => &[],
    }
}

fn member_key(m: &Member) -> String {
    format!("{}.{}", m.component, m.name)
}

// A leading stored-field read already fails if the component is absent.
fn first_read(mut e: &Expr, owner: &str, fields: &Value) -> bool {
    while matches!(e.kind, "binary" | "unary" | "call") && e.keys.is_empty() && !e.args.is_empty() {
        e = &e.args[0];
    }
    e.kind == "field"
        && e.name
            .rsplit_once('.')
            .is_some_and(|(component, field)| component == owner && fields.get(field).is_some())
        && e.args[0].kind == "var"
        && e.args[0].name == "self"
}

impl<'a> Lower<'a> {
    fn charge(&mut self, span: Span, chars: usize) -> Result<()> {
        if self.remaining == 0 || chars > self.output {
            return Err(span.error("member expansion exceeds blueprint budget"));
        }
        self.remaining -= 1;
        self.output -= chars;
        Ok(())
    }

    fn receiver(&self, m: &Member) -> String {
        let target = self.doc.doc["components"][&m.component]["target"]
            .as_str()
            .unwrap();
        format!("ref({target})")
    }

    fn helper(&mut self, name: &str, span: Span, params: Value, expr: String) {
        self.doc
            .locations
            .insert(format!("predicates.{name}"), span);
        self.doc.doc["predicates"][name] = json!({"params": params, "expr": expr});
    }

    fn declare_members(&mut self, members: &'a [Member]) -> Result<()> {
        for m in members {
            let key = member_key(m);
            let component = &m.component;
            let Some(comp) = self.doc.doc["components"].get(component) else {
                return Err(m.span.error(format!("unknown local component {component}")));
            };
            let fields = &comp["fields"];
            if fields.get(&m.name).is_some() {
                let first = self
                    .doc
                    .locate(&format!("components.{component}.fields.{}", m.name));
                return Err(m.span.error(format!(
                    "member {key} conflicts with field at {}:{}",
                    first.line, first.col
                )));
            }
            // Length disambiguates (A_B, C) from (A, B_C) without numbering declarations.
            let name = format!("__mw_{}_{}_{}", component.len(), component, m.name);
            let checked_by_read =
                m.kind != "action" && first_read(expression(&m.spec["expr"]), component, fields);
            self.symbols.insert(
                key,
                Symbol {
                    member: m,
                    name,
                    checked_by_read,
                },
            );
        }
        for m in members {
            let symbol = self.symbols[&member_key(m)].name.clone();
            // Numeric names keep positional order in the native compiler's ordered maps.
            let mut params = json!({"p00000": self.receiver(m)});
            let mut bindings = BTreeMap::from([("self".to_owned(), "p00000".to_owned())]);
            for (i, (name, ty)) in m.params.iter().enumerate() {
                let slot = format!("p{:05}", i + 1);
                params[&slot] = Value::String(ty.clone());
                bindings.insert(name.clone(), slot);
            }
            let expr = if m.kind == "action" {
                format!("has(p00000, {})", m.component)
            } else {
                let mut scope = Scope {
                    bindings: Some(&bindings),
                    present: BTreeSet::from([("p00000".into(), m.component.clone())]),
                    ..Scope::default()
                };
                let result = self.render(expression(&m.spec["expr"]), &mut scope)?;
                // An identity predicate enforces the declared result type.
                let check = format!("__mw_result{symbol}");
                self.helper(
                    &check,
                    m.span,
                    json!({"value": text(&m.spec["returns"])}),
                    "value".into(),
                );
                format!("{check}({result})")
            };
            self.helper(&symbol, m.span, params, expr);
        }
        Ok(())
    }

    fn resolve(&self, e: &Expr, kind: &str) -> Result<&'a Member> {
        let member = self.symbols.get(&e.name).map(|s| s.member);
        let actual = member.map_or("unknown member", |m| m.kind.as_str());
        let Some(m) = member.filter(|m| m.kind == kind) else {
            return Err(e
                .span
                .error(format!("expected {kind} for {}, got {actual}", e.name)));
        };
        if e.args.len() != m.params.len() + 1 {
            return Err(e
                .span
                .error(format!("{} expects {} arguments", e.name, m.params.len())));
        }
        Ok(m)
    }
}
