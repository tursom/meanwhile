//! The host encodes vectors. Native owns the visibility switch and publishes it
//! in the same immutable private root as the graph and its current postings.
use crate::{Error, Result};
use serde_json::{json, Value};
use std::collections::BTreeSet;

const PREFIX: &str = "@engine/visibility/";
const POLICY: &str = "v2_scoped_fidelity";
const INVALID: Error = Error::Invalid("invalid subjective visibility");

fn graph_id(key: &str) -> Option<&str> {
    key.strip_prefix("@subjective/")?.strip_suffix("/graph")
}

pub(super) fn refresh(before: &Value, after: &mut Value) -> Result<()> {
    let rows = after.as_object_mut().ok_or(INVALID)?;
    if let Some(old) = before.as_object() {
        for (key, value) in old {
            if key.starts_with(PREFIX) && rows.get(key) != Some(value) {
                return Err(INVALID);
            }
            if graph_id(key).is_some()
                && value["cognition_policy"] == POLICY
                && rows
                    .get(key)
                    .is_none_or(|g| g["cognition_policy"] != POLICY)
            {
                return Err(INVALID);
            }
        }
    }

    let mut switches = Vec::new();
    for (key, graph) in rows.iter() {
        if key.starts_with(PREFIX) && before.get(key).is_none() {
            return Err(INVALID);
        }
        let Some(id) = graph_id(key) else { continue };
        if graph["cognition_policy"] != POLICY {
            continue;
        }
        let path = format!("{PREFIX}{id}");
        let gate = before.get(&path);
        let parent = before.get(key);
        if gate.is_some() && parent == Some(graph) {
            continue;
        }
        let (actor, gen) = id.split_once('/').ok_or(INVALID)?;
        let generation = gen.parse::<u64>().map_err(|_| INVALID)?;
        if actor.is_empty() || generation == 0 || generation.to_string() != gen {
            return Err(INVALID);
        }

        // Pre-switch v2 roots may already contain revisions and placeholders.
        // Bootstrap from the immutable parent, never from a proposed edit.
        if let Some(old) = parent {
            if old["cognition_policy"] != POLICY {
                return Err(INVALID);
            }
            let baseline = bitmap(actor, generation, old)?;
            if gate.is_some_and(|v| v != &baseline) {
                return Err(INVALID);
            }
            if old == graph {
                switches.push((path, baseline));
                continue;
            }
        } else if gate.is_some() || graph["next"] != 0 {
            // First enable is an empty graph, not a historical import.
            return Err(INVALID);
        }
        let next = bitmap(actor, generation, graph)?;
        if let Some(old) = parent {
            transition(old, graph)?;
        }
        if gate != Some(&next) {
            switches.push((path, next));
        }
    }
    rows.extend(switches);
    Ok(())
}

fn transition(old: &Value, graph: &Value) -> Result<()> {
    let previous = old["nodes"].as_object().ok_or(INVALID)?;
    let nodes = graph["nodes"].as_object().ok_or(INVALID)?;
    if nodes.len() < previous.len() {
        return Err(INVALID);
    }
    for (key, node) in nodes {
        let Some(prior) = previous.get(key) else {
            if node["tier"] != "vivid" || node["version"] != 1 {
                return Err(INVALID);
            }
            continue;
        };
        if prior["version"] == node["version"] {
            if prior != node || old["index"]["vectors"][key] != graph["index"]["vectors"][key] {
                return Err(INVALID);
            }
            continue;
        }
        let version = prior["version"].as_u64().ok_or(INVALID)?;
        if version.checked_add(1) != node["version"].as_u64()
            || prior["kind"] != node["kind"]
            || !(prior["tier"] == "vivid" || (prior["tier"] == "gist" && node["tier"] == "faded"))
        {
            return Err(INVALID);
        }
    }
    Ok(())
}

fn bitmap(actor: &str, generation: u64, graph: &Value) -> Result<Value> {
    let nodes = graph["nodes"].as_object().ok_or(INVALID)?;
    let index = &graph["index"];
    let vectors = index["vectors"].as_object().ok_or(INVALID)?;
    let cues = index["cues"].as_object().ok_or(INVALID)?;
    let count = nodes.len();
    if count > 256 || graph["next"] != count || index.as_object().ok_or(INVALID)?.len() != 2 {
        return Err(INVALID);
    }
    let mut versions = Vec::with_capacity(count);
    let mut tiers = Vec::with_capacity(count);
    let mut vivid = vec![0u32; count.div_ceil(32)];
    let mut expected = BTreeSet::new();
    let mut dimension = None;
    let mut documents = 0;
    for seq in 0..count {
        let key = format!("n{seq}");
        let node = nodes.get(&key).ok_or(INVALID)?;
        let version = node["version"].as_u64().ok_or(INVALID)?;
        let tier = node["tier"].as_str().ok_or(INVALID)?;
        let terms = node["cues"].as_array().ok_or(INVALID)?;
        let content = node["content"].as_str().ok_or(INVALID)?;
        if node["seq"] != seq || version == 0 || terms.len() > 16 {
            return Err(INVALID);
        }
        versions.push(version);
        tiers.push(tier);
        if tier != "vivid" {
            let residue = match tier {
                "gist" => "曾有过相关印象。",
                "faded" => "",
                _ => return Err(INVALID),
            };
            if version == 1
                || content != residue
                || !terms.is_empty()
                || node.get("affordance").is_some()
            {
                return Err(INVALID);
            }
            continue;
        }
        vivid[seq / 32] |= 1u32 << (seq % 32);
        documents += 1;
        let doc = vectors.get(&key).ok_or(INVALID)?;
        let values = doc["values"].as_array().ok_or(INVALID)?;
        if content.trim().is_empty()
            || doc.as_object().ok_or(INVALID)?.len() != 2
            || doc["binding"] != json!([actor, generation, key, version, tier])
            || !(1..=1024).contains(&values.len())
            || *dimension.get_or_insert(values.len()) != values.len()
            || values
                .iter()
                .any(|v| v.as_i64().is_none_or(|x| !(-32767..=32767).contains(&x)))
        {
            return Err(INVALID);
        }
        for term in terms {
            let cue = term.as_str().ok_or(INVALID)?;
            if cue.trim().is_empty() || !expected.insert((cue, seq)) {
                return Err(INVALID);
            }
        }
    }
    // One exact vector binding per vivid node. Each cue must consume one
    // declared membership, independent of host map iteration order.
    if vectors.len() != documents {
        return Err(INVALID);
    }
    for (cue, postings) in cues {
        let entries = postings.as_array().ok_or(INVALID)?;
        if entries.is_empty() {
            return Err(INVALID);
        }
        for binding in entries {
            let key = binding[2].as_str().ok_or(INVALID)?;
            let doc = vectors.get(key).ok_or(INVALID)?;
            let seq = graph["nodes"][key]["seq"].as_u64().ok_or(INVALID)?;
            if &doc["binding"] != binding || !expected.remove(&(cue.as_str(), seq as usize)) {
                return Err(INVALID);
            }
        }
    }
    if !expected.is_empty() {
        return Err(INVALID);
    }
    Ok(json!({"versions":versions, "tiers":tiers, "vivid":vivid}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn bootstrap_validates_the_immutable_parent_even_on_first_edit() -> Result<()> {
        let key = "@subjective/a/1/graph";
        let path = "@engine/visibility/a/1";
        let old = json!({key: {
            "cognition_policy": POLICY, "next": 1,
            "nodes": {"n0": {"seq":0, "kind":"subjective.Thought", "version":4,
                              "tier":"faded", "content":"", "cues":[]}},
            "index": {"cues":{}, "vectors":{}}
        }});
        let mut next = old.clone();
        super::super::refresh(&old, &mut next)?;
        assert_eq!(
            next[path],
            json!({"versions":[4], "tiers":["faded"], "vivid":[0]})
        );
        assert!(old.get(path).is_none());

        let mut forged = old.clone();
        forged[key]["nodes"]["n0"]["version"] = 5.into();
        assert!(refresh(&old, &mut forged).is_err());
        assert!(forged.get(path).is_none());
        let mut stale = old.clone();
        stale[key]["index"]["cues"]["old"] = json!([["a", 1, "n0", 3, "vivid"]]);
        assert!(refresh(&stale, &mut old.clone()).is_err());
        Ok(())
    }

    #[test]
    fn unindexed_roots_cannot_inject_or_remove_sidecars() {
        let mut legacy = json!({"@subjective/a/1/graph":{"cognition_policy":"v1_legacy_retained"}});
        let original = legacy.clone();
        super::super::refresh(&original, &mut legacy).unwrap();
        assert_eq!(original, legacy);
        legacy["@engine/visibility/a/1"] = json!({});
        assert!(super::super::refresh(&original, &mut legacy).is_err());
        assert!(super::super::refresh(&legacy, &mut original.clone()).is_err());
    }
}
