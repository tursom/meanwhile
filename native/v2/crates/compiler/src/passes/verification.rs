//! Bind an authoring-only verification model using the same dependency closure
//! as ordinary expressions. Never used by compile_pack_set or the Runtime.
use super::*;
use mw::{
    verify::{Domain, Expectation, Model},
    Diagnostic, Document, Span,
};

/// `sources` ends with the verification document, not the exported business
/// blueprint. The returned plan contains private query projections for its
/// predicates. All references are resolved before any world is constructed.
pub fn compile(
    sources: &[Document],
    models: &mut [Model],
) -> Result<Arc<CompiledPackSet>, (usize, Diagnostic)> {
    let plan = crate::compile_mw(sources)?;
    if models.is_empty() {
        return Ok(plan);
    }
    let docs = sources
        .iter()
        .enumerate()
        .map(|(i, source)| {
            source
                .blueprint()
                .map_err(|e| (i, source.locate("").error(e)))
        })
        .collect::<Result<Vec<_>, _>>()?;
    let packs = Packages::new(&docs).map_err(|e| Diagnostic::from_kernel(sources, &e))?;
    let Some(index) = docs.len().checked_sub(1) else {
        return Err((0, models[0].span.error("missing verification document")));
    };
    for model in models {
        bind(&packs, &docs[index], &plan, model).map_err(|e| (index, e))?;
    }
    Ok(plan)
}

fn bind(
    packs: &Packages,
    doc: &BlueprintDoc,
    plan: &CompiledPackSet,
    model: &mut Model,
) -> Result<(), Diagnostic> {
    for (name, domain) in &mut model.domains {
        match domain {
            Domain::Nodes(component) => {
                *component = packs
                    .component(doc, component)
                    .map_err(|e| model.span.error(format!("domain {name}: {}", e.message)))?;
                let schema = &plan.comp_schemas[&plan.comp_by_name[component]];
                if schema.target != TargetKind::Node || schema.ephemeral {
                    return Err(model.span.error(format!(
                        "domain {name}: expected persistent node component {component}"
                    )));
                }
            }
            Domain::Values(values)
                if values.iter().collect::<BTreeSet<_>>().len() != values.len() =>
            {
                return Err(model.span.error(format!("domain {name}: duplicate value")))
            }
            Domain::Fresh(ids) if ids.iter().collect::<BTreeSet<_>>().len() != ids.len() => {
                return Err(model.span.error(format!("domain {name}: duplicate ID")))
            }
            _ => (),
        }
    }
    let validate = |span: Span, name: &str, params: &Params, args: &BTreeMap<String, String>| {
        if !params.keys().eq(args.keys()) {
            return Err(span.error(format!(
                "{name}: expected parameters {:?}, got {:?}",
                params.keys(),
                args.keys()
            )));
        }
        for (param, domain) in args {
            let ty = &params[param];
            let inner = ty
                .strip_prefix("optional(")
                .and_then(|t| t.strip_suffix(')'))
                .unwrap_or(ty);
            let valid = match model
                .domains
                .get(domain)
                .ok_or_else(|| span.error(format!("unknown domain {domain}")))?
            {
                Domain::Nodes(_) => matches!(inner, "ref(node)" | "ref(any)" | "ref"),
                Domain::Fresh(_) => inner == "str",
                Domain::Values(values) => values.iter().all(|value| match value {
                    Value::Int(_) => inner == "int",
                    Value::Bool(_) => inner == "bool",
                    Value::Str(s) => {
                        inner == "str"
                            || plan.enums.get(inner).is_some_and(|e| e.values.contains(s))
                    }
                    _ => false,
                }),
            };
            if !valid {
                return Err(span.error(format!(
                    "{name}.{param}: domain {domain} incompatible with {ty}"
                )));
            }
        }
        Ok(())
    };
    let mut actions = BTreeSet::new();
    for entry in &mut model.actions {
        entry.action = packs
            .resolve(doc, &entry.action, |d, key| d.actions.contains_key(key))
            .map_err(|e| entry.span.error(e.message))?;
        if !actions.insert(entry.action.clone()) {
            return Err(entry
                .span
                .error(format!("duplicate explore {}", entry.action)));
        }
        validate(
            entry.span,
            &entry.action,
            &plan.actions[&entry.action].params,
            &entry.args,
        )?;
    }
    for property in &mut model.properties {
        property.view = packs
            .resolve(doc, &property.view, |d, key| d.views.contains_key(key))
            .map_err(|e| property.span.error(e.message))?;
        let view = &plan.views[&property.view];
        if property.expect == Expectation::Empty && property.view.contains(".__mw_verify_") {
            return Err(property.span.error("expected a public diagnostic view"));
        }
        if !matches!(view.body.as_slice(), [QueryStmt::Project { .. }]) {
            return Err(property
                .span
                .error("expected a single projection; bounded queries are not exhaustive"));
        }
        validate(
            property.span,
            &property.view,
            &view.params,
            &property.bindings,
        )?;
    }
    Ok(())
}
