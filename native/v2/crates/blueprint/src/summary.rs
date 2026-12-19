use crate::CompiledPackSet;
use serde_json::{json, Value};
use std::collections::BTreeMap;

/// Shared wire projection for the six-entry host extension and standalone MW tools.
pub fn compiled_summary(packs: &CompiledPackSet) -> Value {
    let schemas: BTreeMap<_, _> = packs
        .comp_by_name
        .iter()
        .map(|(name, id)| (name, json!({"id": id, "schema": packs.comp_schemas[id]})))
        .collect();
    let actions: BTreeMap<_, _> = packs
        .actions
        .iter()
        .map(|(name, a)| {
            (
                name,
                json!({"params": a.params, "required_perm": a.required_perm}),
            )
        })
        .collect();
    let queries: BTreeMap<_, _> = packs
        .queries
        .iter()
        .map(|(name, q)| (name, &q.params))
        .collect();
    let views: BTreeMap<_, _> = packs
        .views
        .iter()
        .map(|(name, v)| (name, &v.params))
        .collect();
    let mut result = json!({
        "pack_digest": packs.pack_digest, "schemas": schemas,
        "ops": {"actions": actions, "queries": queries}, "views": views,
    });
    if !packs.enums.is_empty() {
        result["enums"] = json!(packs.enums);
    }
    if let Some(guide) = &packs.guide {
        // Project only static names. Never serialize plans, notes or conditions
        // into the shared studio / mwc summary.
        let mut titles = BTreeMap::new();
        let mut components = BTreeMap::new();
        let mut lenses = BTreeMap::new();
        for (id, pack) in &guide.packs {
            if let Some(title) = &pack.title {
                titles.insert(id, title);
            }
            for (name, lens) in &pack.lenses {
                if let Some(label) = &lens.label {
                    lenses.insert(format!("{id}.{name}"), label);
                }
            }
            for (name, component) in &pack.components {
                if let Some(label) = &component.label {
                    components.insert(name, label);
                }
            }
        }
        let actions: BTreeMap<_, _> = packs
            .actions
            .iter()
            .filter_map(|(name, a)| Some((name, a.guide.as_ref()?.label.as_ref()?)))
            .collect();
        let queries: BTreeMap<_, _> = packs
            .queries
            .iter()
            .chain(&packs.views)
            .filter_map(|(name, q)| Some((name, q.guide.as_ref()?.label.as_ref()?)))
            .collect();
        result["guide"] = json!({
            "titles": titles, "focus": guide.focus,
            "action_aliases": guide.action_aliases, "query_aliases": guide.query_aliases,
            "labels": {"actions": actions, "queries": queries,
                       "components": components, "lenses": lenses},
        });
    }
    result
}
