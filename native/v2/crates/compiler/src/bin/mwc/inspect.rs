//! Pack-local candidate transitions, never an execution or reachability model.
//! Join lowered statements to bound expressions using the compiler's rule paths.
#[path = "guards.rs"]
mod guards;

use guards::{binding, literal, Field};
use meanwhile_blueprint::{mw::Document, ActionStmt, CompiledPackSet, ExprPlan};
use std::collections::{BTreeMap, BTreeSet};
use std::fmt::Write;
use std::path::PathBuf;

struct WriteSite {
    path: String,
    value_path: String,
    create: bool,
    nested: bool,
    guards_before: usize,
}

struct GuardSite {
    path: String,
    nested: bool,
}

#[derive(Default)]
struct Entry {
    name: String,
    path: String,
    reaction: bool,
    guards: Vec<GuardSite>,
    events: Vec<String>,
    bindings: Vec<String>,
    writes: Vec<WriteSite>,
}

struct Analysis<'a> {
    field: Field<'a>,
    component: &'a str,
    qualified: String,
    plans: BTreeMap<&'a str, &'a ExprPlan>,
}

impl<'a> Analysis<'a> {
    // The selected component is declared locally. Unqualified references to
    // its name resolve locally even if a dependency defines the same name.
    fn selected(&self, name: &str) -> bool {
        name == self.component || name == self.qualified
    }

    fn body(&self, entry: &mut Entry, base: &str, body: &[ActionStmt], nested: bool) {
        use ActionStmt::*;
        for (i, stmt) in body.iter().enumerate() {
            let path = format!("{base}.{i}");
            let field = self.field.name;
            let (create, value_path) = match stmt {
                Guard { .. } | Require { .. } => {
                    entry.guards.push(GuardSite {
                        path: format!("{path}.expr"),
                        nested,
                    });
                    continue;
                }
                Let { .. } | Random { .. } => {
                    entry.bindings.push(path);
                    continue;
                }
                Emit { .. } | Deliver { .. } => {
                    entry.events.push(path);
                    continue;
                }
                Match { arms, .. } => {
                    for (index, arm) in arms.iter().enumerate() {
                        self.body(entry, &format!("{path}.arms.{index}"), arm, true);
                    }
                    continue;
                }
                ForEach { body, .. } | ForEachEdge { body, .. } | StepLoop { body, .. } => {
                    self.body(entry, &format!("{path}.body"), body, true);
                    continue;
                }
                CreateNode { components, .. } | CreateEdge { components, .. } => {
                    entry.bindings.push(path.clone());
                    let Some(c) = components.keys().find(|c| self.selected(c)) else {
                        continue;
                    };
                    (true, format!("{path}.components.{c}.{field}"))
                }
                SetField {
                    component,
                    field: key,
                    ..
                } if self.selected(component) && key == field => (false, format!("{path}.value")),
                Patch {
                    component, fields, ..
                } if self.selected(component) && fields.contains_key(field) => {
                    (false, format!("{path}.fields.{field}"))
                }
                _ => continue,
            };
            entry.writes.push(WriteSite {
                path,
                value_path,
                create,
                nested,
                guards_before: entry.guards.len(),
            });
        }
    }

    fn infer(
        &self,
        entry: &Entry,
        site: &WriteSite,
    ) -> Result<(Vec<Option<&'a str>>, &'a str), &'static str> {
        if entry.reaction {
            return Err("reaction_write");
        }
        if site.nested {
            return Err(if site.path.contains(".arms.") {
                "match_write"
            } else {
                "loop_write"
            });
        }
        // Do not reuse a pre-write guard for a later write, or present
        // intermediate effects as if they were committed transitions.
        if entry.writes.len() != 1 {
            return Err("multiple_writes_possible_alias");
        }
        let value = self
            .plans
            .get(site.value_path.as_str())
            .ok_or("implicit_initial_value")?;
        let to = literal(value).ok_or("dynamic_target")?;
        if site.create {
            return Ok((vec![None], to));
        }
        let receiver = self
            .plans
            .get(format!("{}.target", site.path).as_str())
            .and_then(|p| binding(p))
            .ok_or("indirect_receiver")?;
        let mut guards = Vec::new();
        for guard in &entry.guards[..site.guards_before] {
            // A check inside an earlier loop need not have run at all.
            if !guard.nested {
                guards.push(
                    *self
                        .plans
                        .get(guard.path.as_str())
                        .ok_or("missing_guard_plan")?,
                );
            }
        }
        let from = self.field.sources(receiver, guards)?;
        Ok((from.into_iter().map(Some).collect(), to))
    }
}

struct Edge<'a> {
    entry: &'a Entry,
    site: &'a WriteSite,
    from: Option<&'a str>,
    to: &'a str,
}

struct Unknown<'a> {
    name: &'a str,
    path: String,
    reason: &'static str,
}

struct Graph<'a> {
    selector: &'a str,
    enum_name: &'a str,
    states: &'a BTreeSet<String>,
    finals: BTreeSet<&'a str>,
    edges: Vec<Edge<'a>>,
    unknowns: Vec<Unknown<'a>>,
}

pub(super) fn render(
    doc: &Document,
    packs: &CompiledPackSet,
    selector: &str,
    diagram: bool,
    files: &[PathBuf],
) -> Result<String, String> {
    let (component, name) = selector
        .split_once('.')
        .filter(|(c, f)| !c.is_empty() && !f.is_empty() && !f.contains('.'))
        .ok_or("expected Component.field")?;
    let qualified = format!("{}.{component}", doc.id());
    let id = *packs
        .comp_by_name
        .get(&qualified)
        .ok_or_else(|| format!("unknown local component: {component}"))?;
    let schema = packs.comp_schemas[&id]
        .fields
        .get(name)
        .ok_or_else(|| format!("unknown field: {selector}"))?;
    let states = &packs
        .enums
        .get(&schema.ty)
        .filter(|e| !e.open)
        .ok_or_else(|| format!("{selector} must be a closed enum field"))?
        .values;
    let plans = packs
        .expr_plans
        .iter()
        .enumerate()
        .filter_map(|(i, plan)| {
            let source = packs.source_map.get(&(i as u32))?;
            (source.pack_id == doc.id()).then_some((source.rule.as_str(), plan))
        })
        .collect();
    let analysis = Analysis {
        field: Field {
            component: id,
            name,
        },
        component,
        qualified,
        plans,
    };
    let blueprint = doc.blueprint()?;
    let mut entries = Vec::new();
    for (name, action) in &blueprint.actions {
        let path = format!("actions.{name}");
        let mut entry = Entry {
            name: name.clone(),
            path: path.clone(),
            guards: (0..action.guards.len())
                .map(|i| GuardSite {
                    path: format!("{path}.guards.{i}"),
                    nested: false,
                })
                .collect(),
            ..Entry::default()
        };
        analysis.body(&mut entry, &format!("{path}.body"), &action.body, false);
        entries.push(entry);
    }
    for (i, reaction) in blueprint.reactions.iter().enumerate() {
        let path = format!("reactions.{i}");
        let mut entry = Entry {
            name: format!("on {}", reaction.on),
            path: path.clone(),
            reaction: true,
            guards: reaction
                .filter_expr
                .iter()
                .map(|_| GuardSite {
                    path: format!("{path}.where"),
                    nested: false,
                })
                .collect(),
            ..Entry::default()
        };
        analysis.body(&mut entry, &format!("{path}.body"), &reaction.body, false);
        entries.push(entry);
    }
    entries.sort_by_key(|e| {
        let span = doc.locate(&e.path);
        (span.file, span.start)
    });
    let mut edges = Vec::new();
    let mut unknowns = Vec::new();
    let mut finals: BTreeSet<_> = states.iter().map(String::as_str).collect();
    for (i, dependency) in blueprint.requires.iter().enumerate() {
        unknowns.push(Unknown {
            name: &dependency.id,
            path: format!("requires.{i}"),
            reason: "dependency_outside_scope",
        });
    }
    for entry in &entries {
        for site in &entry.writes {
            match analysis.infer(entry, site) {
                Ok((sources, to)) => {
                    for from in sources {
                        if let Some(s) = from {
                            finals.remove(s);
                        }
                        edges.push(Edge {
                            entry,
                            site,
                            from,
                            to,
                        });
                    }
                }
                Err(reason) => unknowns.push(Unknown {
                    name: &entry.name,
                    path: site.path.clone(),
                    reason,
                }),
            }
        }
    }
    let graph = Graph {
        selector,
        enum_name: &schema.ty,
        states,
        finals,
        edges,
        unknowns,
    };
    Ok(if diagram {
        mermaid(doc, &graph, files)
    } else {
        report(doc, &analysis, &entries, &graph, files)
    })
}

fn report(
    doc: &Document,
    analysis: &Analysis,
    entries: &[Entry],
    graph: &Graph,
    files: &[PathBuf],
) -> String {
    // Build the same JSON value type as Document without adding a CLI dependency.
    fn blank<T: Default>(_: &T) -> T {
        T::default()
    }
    let json = || blank(&doc.doc);
    let location = |path: &str| {
        let span = doc.locate(path);
        let mut item = json();
        item["path"] = path.into();
        item["span"]["line"] = span.line.into();
        item["span"]["col"] = span.col.into();
        item["span"]["start"] = span.start.into();
        item["span"]["end"] = span.end.into();
        if files.len() > 1 {
            item["span"]["file"] = files[span.file]
                .file_name()
                .unwrap()
                .to_string_lossy()
                .as_ref()
                .into();
        }
        item
    };
    // Only declaration and statement paths (not qualified map keys) are
    // dereferenced here. Keep lowered expressions, not guessed source text.
    let at = |path: &str| {
        path.split('.')
            .fold(&doc.doc, |v, key| match key.parse::<usize>() {
                Ok(index) => &v[index],
                Err(_) => &v[key],
            })
    };
    let statement = |path: &str| {
        let mut item = location(path);
        item["statement"] = at(path).clone();
        item
    };
    let mut result = json();
    result["pack"] = doc.id().into();
    result["scope"] = "local expression reads and action/reaction writes; candidates, not reachability or authorization".into();
    result["field"] = graph.selector.into();
    let component = analysis.component;
    let name = analysis.field.name;
    result["field_span"] =
        location(&format!("components.{component}.fields.{name}"))["span"].clone();
    result["enum"] = graph.enum_name.into();
    result["states"] = graph
        .states
        .iter()
        .map(String::as_str)
        .collect::<Vec<_>>()
        .into();
    result["candidate_finals"] = graph.finals.iter().copied().collect::<Vec<_>>().into();
    result["reads"] = analysis
        .plans
        .iter()
        .filter(|(_, p)| analysis.field.reads(p))
        .map(|(path, _)| {
            let mut read = location(path);
            if let Some(expr) = at(path).as_str() {
                read["expr"] = expr.into();
            }
            read
        })
        .collect::<Vec<_>>()
        .into();
    result["entries"] = entries
        .iter()
        .map(|e| {
            let mut item = location(&e.path);
            let decl = at(&e.path);
            item["name"] = e.name.clone().into();
            if e.reaction {
                item["on"] = decl["on"].clone();
            } else {
                item["required_perm"] = decl["required_perm"].clone();
                item["params"] = decl["params"].clone();
            }
            item["guards"] = e
                .guards
                .iter()
                .map(|site| {
                    let path = &site.path;
                    let mut guard = location(path);
                    guard["nested"] = site.nested.into();
                    guard["expr"] = at(path).clone();
                    if let Some(parent) = path.strip_suffix(".expr") {
                        if let Some(reason) = at(parent).get("reason") {
                            guard["reason"] = reason.clone();
                        }
                    }
                    guard
                })
                .collect::<Vec<_>>()
                .into();
            item["bindings"] = e
                .bindings
                .iter()
                .map(|p| statement(p))
                .collect::<Vec<_>>()
                .into();
            item["events"] = e
                .events
                .iter()
                .map(|p| statement(p))
                .collect::<Vec<_>>()
                .into();
            item["writes"] = e
                .writes
                .iter()
                .map(|s| statement(&s.path))
                .collect::<Vec<_>>()
                .into();
            item
        })
        .collect::<Vec<_>>()
        .into();
    result["transitions"] = graph
        .edges
        .iter()
        .map(|edge| {
            let mut item = location(&edge.site.path);
            let stmt = at(&edge.site.path);
            item["action"] = edge.entry.name.clone().into();
            item["op"] = stmt["op"].clone();
            item["entity"] = stmt[if edge.site.create { "bind" } else { "target" }].clone();
            item["from"] = edge.from.into();
            item["to"] = edge.to.into();
            item
        })
        .collect::<Vec<_>>()
        .into();
    result["unresolved"] = graph
        .unknowns
        .iter()
        .map(|u| {
            let mut item = location(&u.path);
            item["name"] = u.name.into();
            item["reason"] = u.reason.into();
            item
        })
        .collect::<Vec<_>>()
        .into();
    result.to_string()
}

// Only generated IDs participate in Mermaid syntax. Enum strings are arbitrary
// user data; quote labels and use Mermaid's numeric entity form for punctuation.
fn label(text: &str) -> String {
    let mut out = String::new();
    for ch in text.chars() {
        if ch.is_alphanumeric() || matches!(ch, ' ' | '_' | '.') {
            out.push(ch);
        } else {
            write!(out, "#{};", ch as u32).unwrap();
        }
    }
    out
}

fn mermaid(doc: &Document, graph: &Graph, files: &[PathBuf]) -> String {
    let position = |path: &str| {
        let span = doc.locate(path);
        if files.len() > 1 {
            format!(
                "{}:L{}",
                label(&files[span.file].file_name().unwrap().to_string_lossy()),
                span.line
            )
        } else {
            format!("L{}", span.line)
        }
    };
    let mut out = format!(
        "flowchart LR\n    %% {}.{}: local candidates only; guards may reject\n",
        doc.id(),
        graph.selector
    );
    let mut ids = BTreeMap::new();
    for (i, s) in graph.states.iter().enumerate() {
        ids.insert(s.as_str(), format!("s{i}"));
        let suffix = if graph.finals.contains(s.as_str()) {
            " (candidate final)"
        } else {
            ""
        };
        writeln!(out, "    s{i}[\"{}{suffix}\"]", label(s)).unwrap();
    }
    if graph.edges.iter().any(|e| e.from.is_none()) {
        out.push_str("    initial((create))\n");
    }
    for edge in &graph.edges {
        let src = edge.from.map_or("initial", |s| ids[s].as_str());
        let line = position(&edge.site.path);
        writeln!(
            out,
            "    {src} -->|\"{} · {line}\"| {}",
            label(&edge.entry.name),
            ids[edge.to]
        )
        .unwrap();
    }
    for (i, u) in graph.unknowns.iter().enumerate() {
        let line = position(&u.path);
        writeln!(
            out,
            "    u{i}[\"Unresolved: {} · {} · {line}\"]",
            label(u.name),
            u.reason
        )
        .unwrap();
    }
    out.pop();
    out
}
