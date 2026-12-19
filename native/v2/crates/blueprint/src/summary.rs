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
    result
}
