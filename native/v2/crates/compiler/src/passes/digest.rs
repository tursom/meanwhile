//! Package identity covers declarations as well as executable rules. A VM plan
//! alone omits facets, migration inputs, unused declaration signatures, etc.
use super::{expr::normalize, *};
use sha2::{Digest, Sha256};

/// The cache fast path must recognize *validated inputs*, not just equivalent
/// programs. A reformatted expression can exceed a parser or expansion budget.
pub(super) fn input_key(packs: &Packages) -> Check<Hash32> {
    let mut hash = Sha256::new();
    hash.update(b"meanwhile/compile-input/v1\0");
    let mut meter = BudgetMeter::new(BudgetLimit::default());
    for &doc in &packs.order {
        access::check_depth(doc)?;
        let bytes = doc.canonical_bytes();
        meter
            .charge(BudgetKind::Bytes, bytes.len() as u64)
            .map_err(|e| at(e, doc, "pack"))?;
        append(&mut hash, &bytes);
    }
    Ok(Hash32(hash.finalize().into()))
}

fn append(hash: &mut Sha256, bytes: &[u8]) {
    hash.update((bytes.len() as u64).to_be_bytes());
    hash.update(bytes);
}

/// Consume the temporary, type-bound documents only after all checks succeed.
/// The original source documents and their storage identities stay untouched.
pub(super) fn program(docs: &mut [BlueprintDoc]) -> Check<Hash32> {
    let mut hash = Sha256::new();
    hash.update(b"meanwhile.blueprint/2\0edge-first-128/v1\0expr-ast/v1\0");
    for doc in docs {
        normalize_doc(doc).map_err(|e| at(e, doc, "pack"))?;
        append(&mut hash, &doc.canonical_bytes());
    }
    Ok(Hash32(hash.finalize().into()))
}

pub(super) fn inherited(docs: Hash32, layout: &BTreeMap<String, CompTypeId>) -> Hash32 {
    let mut hash = Sha256::new();
    hash.update(b"meanwhile.blueprint/2\0inherited-edge-first-128/v1\0compiler/v1\0vm/v1\0");
    hash.update(docs.0);
    hash.update((layout.len() as u64).to_be_bytes());
    for (name, id) in layout {
        append(&mut hash, name.as_bytes());
        hash.update(id.0.to_be_bytes());
    }
    Hash32(hash.finalize().into())
}

// Only ExprAst slots are rewritten. Default strings, slot names, enum values,
// permissions, claim paths and the order of effects are ordinary document data.
fn normalize_doc(doc: &mut BlueprintDoc) -> Check<()> {
    for checks in doc
        .components
        .values_mut()
        .map(|s| &mut s.checks)
        .chain(doc.value_types.values_mut().map(|s| &mut s.checks))
        .chain(
            doc.value_templates
                .values_mut()
                .flat_map(|t| std::iter::once(&mut t.body).chain(t.locals.values_mut()))
                .map(|s| &mut s.checks),
        )
    {
        checks.values_mut().try_for_each(normalize)?;
    }
    if let Some(guide) = nonempty(&mut doc.guide) {
        for note in &mut guide.notes {
            note.when.iter_mut().try_for_each(normalize)?;
        }
        for lens in guide.lenses.values_mut() {
            lens.when.iter_mut().try_for_each(normalize)?;
        }
    }
    for pred in doc
        .capabilities
        .values_mut()
        .chain(doc.predicates.values_mut())
    {
        normalize(&mut pred.expr)?;
    }
    for index in doc.indexes.values_mut() {
        index.filter_expr.iter_mut().try_for_each(normalize)?;
    }
    for point in doc.extension_points.values_mut() {
        point.hooks.values_mut().try_for_each(normalize)?;
    }
    for action in doc.actions.values_mut() {
        if let Some(guide) = nonempty(&mut action.guide) {
            guide.when.iter_mut().try_for_each(normalize)?;
        }
        action.guards.iter_mut().try_for_each(normalize)?;
        body(&mut action.body)?;
    }
    for rule in &mut doc.reactions {
        rule.filter_expr.iter_mut().try_for_each(normalize)?;
        body(&mut rule.body)?;
    }
    for query in doc.queries.values_mut().chain(doc.views.values_mut()) {
        if let Some(guide) = nonempty(&mut query.guide) {
            guide.when.iter_mut().try_for_each(normalize)?;
        }
        for stmt in &mut query.body {
            use QueryStmt::*;
            match stmt {
                IndexMin {
                    prefix, gt, lte, ..
                }
                | IndexRange {
                    prefix, gt, lte, ..
                } => {
                    prefix
                        .iter_mut()
                        .chain(gt)
                        .chain(lte)
                        .try_for_each(normalize)?;
                }
                TextSearch { query, .. } | SemanticSearch { query, .. } => normalize(query)?,
                GraphOp { seed, graph } => {
                    seed.iter_mut().try_for_each(normalize)?;
                    graph_op(graph)?;
                }
                ExpandOverlay { evidence_ref, .. } => normalize(evidence_ref)?,
                Project {
                    filter_expr,
                    fields,
                } => {
                    filter_expr
                        .iter_mut()
                        .chain(fields.values_mut())
                        .try_for_each(normalize)?;
                }
            }
        }
    }
    for migration in &mut doc.migrations {
        for MigrationStep::TransformComponent { fields, .. } in &mut migration.steps {
            fields.values_mut().try_for_each(normalize)?;
        }
        for assertion in &mut migration.assertions {
            normalize(&mut assertion.expr)?;
        }
    }
    if let Some(install) = &mut doc.installation {
        for InstallationStep::AttachComponent { select, fields, .. } in &mut install.steps {
            normalize(select)?;
            fields.values_mut().try_for_each(normalize)?;
        }
    }
    Ok(())
}

// Empty guide blocks have the same program identity as absent blocks.
fn nonempty<T: Default + PartialEq>(guide: &mut Option<T>) -> Option<&mut T> {
    if guide.as_ref().is_some_and(|g| *g == T::default()) {
        *guide = None;
    }
    guide.as_mut()
}

fn body(stmts: &mut [ActionStmt]) -> Check<()> {
    use ActionStmt::*;
    for stmt in stmts {
        match stmt {
            Guard { expr } | Require { expr, .. } => normalize(expr)?,
            Let { value, .. } => normalize(value)?,
            Match { selector, arms } => {
                normalize(selector)?;
                for arm in arms {
                    body(arm)?;
                }
            }
            Random { low, high, .. } => {
                normalize(low)?;
                normalize(high)?;
            }
            Claim { target, .. } | DeleteNode { target } | DeleteEdge { target } => {
                normalize(target)?
            }
            CreateNode { id, components, .. } | CreateEdge { id, components, .. } => {
                normalize(id)?;
                for fields in components.values_mut() {
                    fields.values_mut().try_for_each(normalize)?;
                }
                if let CreateEdge { from, to, .. } = stmt {
                    normalize(from)?;
                    normalize(to)?;
                }
            }
            Transfer {
                from, to, amount, ..
            } => {
                normalize(from)?;
                normalize(to)?;
                normalize(amount)?;
            }
            Patch { target, fields, .. } => {
                normalize(target)?;
                fields.values_mut().try_for_each(normalize)?;
            }
            SetField { target, value, .. } => {
                normalize(target)?;
                normalize(value)?;
            }
            Emit { fields, .. }
            | Deliver { fields, .. }
            | Bridge { fields, .. }
            | Barrier { fields, .. }
            | ReduceHooks { args: fields, .. } => {
                fields.values_mut().try_for_each(normalize)?;
            }
            StepLoop {
                clock,
                target,
                body: inner,
                ..
            } => {
                normalize(clock)?;
                normalize(target)?;
                body(inner)?;
            }
            ForEachEdge {
                seed, body: inner, ..
            } => {
                normalize(seed)?;
                body(inner)?;
            }
            ForEach {
                seed,
                graph,
                body: inner,
                ..
            } => {
                normalize(seed)?;
                graph_op(graph)?;
                body(inner)?;
            }
            YieldBoundary => {}
        }
    }
    Ok(())
}

fn graph_op(graph: &mut GraphAst) -> Check<()> {
    use GraphAst::*;
    let guard = match graph {
        Neighbors {
            edge_guard,
            node_filter,
            ..
        }
        | Traverse {
            edge_guard,
            node_filter,
            ..
        } => {
            node_filter.iter_mut().try_for_each(normalize)?;
            edge_guard
        }
        Aggregate {
            edge_guard,
            value_expr,
            ..
        } => {
            normalize(value_expr)?;
            edge_guard
        }
        ShortestPath {
            edge_guard,
            cost_expr,
            target_filter,
            ..
        } => {
            normalize(cost_expr)?;
            target_filter.iter_mut().try_for_each(normalize)?;
            edge_guard
        }
        Propagate {
            edge_guard,
            hop_step,
            ..
        } => {
            normalize(hop_step)?;
            edge_guard
        }
    };
    guard.iter_mut().try_for_each(normalize)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::compile_pack_set;

    #[test]
    fn legacy_mw_and_yaml_have_the_original_guide_free_identity() {
        let source =
            "pack demo @1\naction A() requires write {}\nview V() { project { title: 1 } }";
        let mw = mw::parse(source).unwrap().blueprint().unwrap();
        let yaml = BlueprintDoc::from_yaml(
            "format: meanwhile.blueprint/2\npack: {id: demo, version: 1}\n\
             actions: {A: {required_perm: write, body: []}}\n\
             views: {V: {body: [{op: project, fields: {title: '1'}}]}}",
        )
        .unwrap();
        assert_eq!(mw.canonical_bytes(), yaml.canonical_bytes());
        let mut empty = yaml.clone();
        empty.guide = Some(PackGuide::default());
        empty.actions.get_mut("A").unwrap().guide = Some(ActionGuide::default());
        empty.views.get_mut("V").unwrap().guide = Some(ViewGuide::default());
        for doc in [mw, yaml, empty] {
            let plan = compile_pack_set(&[doc]).unwrap();
            // Recorded with the pre-guide compiler, including the legacy field order.
            assert_eq!(
                plan.pack_digest.0,
                [
                    165, 165, 203, 173, 10, 131, 74, 162, 61, 168, 180, 163, 231, 147, 26, 241,
                    205, 206, 219, 30, 94, 59, 69, 109, 180, 98, 78, 64, 91, 242, 71, 255,
                ]
            );
            assert!(compiled_summary(&plan).get("guide").is_none());
        }
    }

    #[test]
    fn guide_conditions_are_normalized_but_text_is_literal() {
        let source = r#"format: meanwhile.blueprint/2
pack: {id: demo, version: 1}
guide:
  title: Example
  focus: {x: {type: int}}
  notes: [{text: 'x + y', when: 'x > 0'}]
  lenses: {detail: {label: Detail, views: [demo.V], when: 'x > 1'}}
actions:
  A: {required_perm: write, body: [], guide: {label: Run, alias: run, after: 'a + b', when: 'x > 2'}}
views:
  V: {body: [{op: project, fields: {title: '1'}}], guide: {alias: read, when: 'x > 3'}}
queries:
  Q: {body: [{op: project, fields: {title: '1'}}], guide: {label: List, when: 'x > 4'}}
"#;
        let compile =
            |src: &str| compile_pack_set(&[BlueprintDoc::from_yaml(src).unwrap()]).unwrap();
        let plan = compile(source);
        for n in 0..5 {
            let change =
                |expr: &str| compile(&source.replace(&format!("x > {n}"), expr)).pack_digest;
            assert_eq!(plan.pack_digest, change(&format!("((x)>{n})")));
            assert_ne!(plan.pack_digest, change(&format!("x >= {n}")));
        }
        assert_ne!(
            plan.pack_digest,
            compile(&source.replace("x + y", "x+y")).pack_digest
        );
        assert_ne!(
            plan.pack_digest,
            compile(&source.replace("a + b", "a+b")).pack_digest
        );
        let summary = compiled_summary(&plan);
        let guide = &summary["guide"];
        assert_eq!(guide["titles"]["demo"], "Example");
        assert_eq!(guide["action_aliases"]["run"], "demo.A");
        assert_eq!(guide["query_aliases"]["read"], "demo.V");
        assert_eq!(guide["labels"]["queries"]["demo.Q"], "List");
        assert!(!guide.to_string().contains("x + y"));
        assert!(!guide.to_string().contains("when"));
    }
}
