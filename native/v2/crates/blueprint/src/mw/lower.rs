//! Resolve ordinary functions and component members, then lower MW to blueprint/2 JSON.
use super::ir::*;
use super::{builtin, precedence, Diagnostic, Document, ExternalCall, Span};
use serde_json::{json, Map, Value};
use std::collections::{BTreeMap, BTreeSet};

mod body;
mod expr;
#[cfg(test)]
mod tests;

type Result<T, E = Diagnostic> = std::result::Result<T, E>;

#[derive(Clone, Default)]
struct Scope<'a> {
    // Only stable slots and literals may be substituted across statements.
    bindings: BTreeMap<String, String>,
    // Function and inlined action bodies must never capture caller variables.
    closed: bool,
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
    // Ordinary functions use bare names, component members use Component.name.
    symbols: BTreeMap<String, Symbol<'a>>,
    checked: BTreeSet<String>,
    calls: Vec<String>,
    // Fresh slots for each expansion of member action locals.
    next_local: usize,
    // Wire slots visible to an expression, including the caller's own names.
    slots: BTreeSet<String>,
    remaining: usize,
    output: usize,
    metadata: usize,
}

const SECTIONS: [&str; 6] = [
    "guide",
    "indexes",
    "actions",
    "queries",
    "views",
    "reactions",
];

pub(super) fn lower(parsed: Parsed, files: &[(&str, &str)]) -> Result<Document, Diagnostic> {
    let mut lower = Lower {
        doc: Document {
            doc: parsed.header,
            locations: parsed.locations,
            external_calls: Vec::new(),
            validation_actions: BTreeMap::new(),
        },
        symbols: BTreeMap::new(),
        checked: BTreeSet::new(),
        calls: Vec::new(),
        next_local: 0,
        slots: BTreeSet::new(),
        remaining: 200_000,
        output: 8 << 20,
        metadata: 64 << 20,
    };
    // Make the entire local namespace visible before rendering any expressions.
    for d in &parsed.declarations {
        if d.section != "value_templates" && !SECTIONS.contains(&d.section.as_str()) {
            lower.declaration(d)?;
        }
    }
    lower.declare_members(&parsed.members, files)?;
    for d in parsed
        .declarations
        .iter()
        .filter(|d| d.section == "value_templates")
    {
        for (key, node) in &d.spec {
            let value = lower.value(
                node,
                &format!("value_templates.{}.{key}", d.name),
                &mut Scope::default(),
            )?;
            lower.doc.doc["value_templates"][&d.name][key] = value;
        }
    }
    // 模式先于函数声明建立，约束表达式则必须等函数符号表完整后再解析调用。
    for d in &parsed.declarations {
        if let Some(checks) = d.spec.get("checks") {
            let path = format!("{}.{}.checks", d.section, d.name);
            let value = lower.value(checks, &path, &mut Scope::default())?;
            lower.doc.doc[&d.section][&d.name]["checks"] = value;
        }
    }
    for section in SECTIONS {
        for d in parsed.declarations.iter().filter(|d| d.section == section) {
            if section == "guide" {
                lower.doc.doc["guide"] = lower.guide_fields(&d.spec, "guide")?;
            } else {
                lower.declaration(d)?;
            }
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
    if m.component.is_empty() {
        m.name.clone()
    } else {
        format!("{}.{}", m.component, m.name)
    }
}

// A leading stored-field read already fails if the component is absent.
fn first_read(mut e: &Expr, owner: &str, fields: &Value) -> bool {
    // Only the subject of a value match is guaranteed to run before its arms.
    while matches!(e.kind, "binary" | "unary" | "call" | "match" | "member") && !e.args.is_empty() {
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
    // The pack guide is a singleton, not a map of named declarations. Each
    // when is independent: no guard, parameter or presence facts carry over.
    fn guide_fields(&mut self, fields: &Object, path: &str) -> Result<Value> {
        let mut result = Map::new();
        for (key, node) in fields {
            let value = match node {
                Node::Json(value) => value.clone(),
                Node::Object(fields) => self.guide_fields(fields, &format!("{path}.{key}"))?,
                Node::List(notes) => {
                    let mut values = Vec::with_capacity(notes.len());
                    for (i, note) in notes.iter().enumerate() {
                        let Node::Object(note) = note else {
                            unreachable!()
                        };
                        values.push(self.guide_fields(note, &format!("{path}.{key}.{i}"))?);
                    }
                    Value::Array(values)
                }
                Node::Expr(e) => {
                    self.doc.locations.insert(format!("{path}.{key}"), e.span);
                    let expr = self.render(e, &mut Scope::default())?;
                    self.charge(e.span, expr.chars().count())?;
                    Value::String(expr)
                }
                Node::Body(_) | Node::Arms(_) | Node::Components(_) => unreachable!(),
            };
            result.insert(key.clone(), value);
        }
        Ok(Value::Object(result))
    }

    fn local(&mut self) -> String {
        self.next_local += 1;
        format!("__mw_local{}", self.next_local)
    }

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

    fn declare_members(&mut self, members: &'a [Member], files: &[(&str, &str)]) -> Result<()> {
        for m in members {
            let key = member_key(m);
            let component = &m.component;
            if component.is_empty() {
                self.symbols.insert(
                    key,
                    Symbol {
                        member: m,
                        name: m.name.clone(),
                        checked_by_read: false,
                    },
                );
                continue;
            }
            let Some(comp) = self.doc.doc["components"].get(component) else {
                return Err(m.span.error(format!("unknown local component {component}")));
            };
            let fields = &comp["fields"];
            if fields.get(&m.name).is_some() {
                let field = self
                    .doc
                    .locate(&format!("components.{component}.fields.{}", m.name));
                if field.file != 0 && (field.file, field.start) > (m.span.file, m.span.start) {
                    return Err(field.error(format!(
                        "field {key} conflicts with member at {}",
                        m.span.label(files)
                    )));
                }
                return Err(m.span.error(format!(
                    "member {key} conflicts with field at {}",
                    field.label(files)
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
            let mut params = json!({});
            let mut bindings = BTreeMap::new();
            let mut present = BTreeSet::new();
            if !m.component.is_empty() {
                params["p00000"] = self.receiver(m).into();
                bindings.insert("self".into(), "p00000".into());
                present.insert(("p00000".into(), m.component.clone()));
            }
            for (name, ty) in &m.params {
                let slot = super::parameter_slot(bindings.len());
                params[&slot] = Value::String(ty.clone());
                bindings.insert(name.clone(), slot);
            }
            let expr = if m.kind == "action" {
                format!("has(p00000, {})", m.component)
            } else {
                self.slots = bindings.values().cloned().collect();
                let mut scope = Scope {
                    bindings,
                    closed: true,
                    present,
                    ..Scope::default()
                };
                let body = expression(&m.spec["expr"]);
                let result = self.render(body, &mut scope)?;
                self.doc
                    .locations
                    .insert(format!("predicates.{symbol}.expr"), body.span);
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
        self.slots.clear();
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
