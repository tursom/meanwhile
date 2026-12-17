//! Invariants common to all trusted story hosts. Low-level graph stores do not
//! have a story manifest and use the generic transaction contract instead.
use crate::{Error, Intent, Outcome, Result};
use serde_json::Value;

mod windows;

pub const MANIFEST: &str = "@scope/manifest";
pub(crate) const COGNITION: &str = "@cognition/window/1";
pub const SOURCE_FORMAT: &str = "meanwhile.scopes/2";
pub const CONTRIBUTION_FORMAT: &str = "meanwhile.scopes/3";

fn journal_owned(key: &str) -> bool {
    key == "$serial"
        || key == crate::journal::UNBOUND
        || key == crate::journal::layers::POLICY
        || key.starts_with("events/")
        || key.starts_with("@order/")
        || key.starts_with("@scope/event_sources/")
        || key.starts_with("@scope/ingress/")
        || (key.starts_with("@scope/actors/")
            && (key.contains("/contributions/")
                || key.ends_with("/recall/1")
                || key.ends_with("/retained/1")
                || key.ends_with("/matters/1")
                || key.contains("/recognition/")
                || key.contains("/cues/")
                || key.ends_with("/observations/next")))
}

fn observation(key: &str) -> bool {
    key.starts_with("@scope/actors/") && key.contains("/observations/rows/")
}

fn rehearsal(old: &Value, new: &Value, next: &Value) -> bool {
    let Some(subject) = old["subject"].as_str() else {
        return false;
    };
    if next["turn"]["graph"]["recall"][subject] != old["event"] {
        return false;
    }
    let (Some(before), Some(after)) = (old.as_object(), new.as_object()) else {
        return false;
    };
    before.keys().chain(after.keys()).all(|k| {
        matches!(
            k.as_str(),
            "base" | "stability" | "last_strengthened" | "strengthened_turn"
        ) || before.get(k) == after.get(k)
    })
}

fn amount(value: &Value) -> Result<u64> {
    value
        .as_u64()
        .ok_or(Error::Invalid("invalid world counter"))
}

pub fn validate(
    intent: &Intent,
    state: &Value,
    private: &Value,
    outcome: &Outcome,
    preview: bool,
) -> Result<Vec<String>> {
    let mut rehearsed = Vec::new();
    if private.get(MANIFEST).is_none() {
        return Ok(rehearsed);
    }
    let next = &outcome.state;
    let updated = &outcome.private;
    if !matches!(
        private[MANIFEST].as_str(),
        Some(
            "meanwhile.scopes/1"
                | SOURCE_FORMAT
                | CONTRIBUTION_FORMAT
                | crate::recall::FORMAT
                | crate::journal::layers::FORMAT
                | crate::journal::matters::FORMAT
        )
    ) || updated[MANIFEST] != private[MANIFEST]
        || ["story_id", "world_id", "schema_version"]
            .iter()
            .any(|&key| state[key] != next[key])
    {
        return Err(Error::Invalid("world identity changed"));
    }
    let play = match intent.kind.as_str() {
        "play" => true,
        "play.matters" if private[MANIFEST] == crate::journal::matters::FORMAT => true,
        "subjective.patch" | "cognition.answer" | "cognition.step"
            if !preview && crate::journal::layers::enabled(&private[MANIFEST]) =>
        {
            false
        }
        "play.cognition" if !preview && crate::journal::layers::enabled(&private[MANIFEST]) => true,
        "author.preview" if preview => false,
        "author.apply" if !preview => false,
        "visit" | "depart" | "control" | "evolution.upgrade" => false,
        _ => return Err(Error::Invalid("unknown story operation")),
    };
    if play != outcome.journal.is_some() {
        return Err(Error::Invalid("missing or unexpected journal"));
    }
    // These tables can change only inside Journal::apply, never via host edits.
    let baseline = private.as_object().ok_or(Error::Missing)?;
    let proposed = updated.as_object().ok_or(Error::Missing)?;
    let operation = intent.kind.as_str();
    windows::validate(intent, state, private, outcome, play)?;
    // A trusted cognition commit is a zero-time private update. In particular
    // it cannot replace a world object, a different receiver or an audit link.
    let keys = baseline.keys().chain(proposed.keys());
    let private_step = matches!(
        operation,
        "subjective.patch" | "cognition.answer" | "cognition.step"
    );
    if private_step {
        if state
            .as_object()
            .ok_or(Error::Missing)?
            .keys()
            .chain(next.as_object().ok_or(Error::Missing)?.keys())
            .any(|k| k != "step" && k != "turn" && state.get(k) != next.get(k))
        {
            return Err(Error::Invalid("invalid subjective publication"));
        }
    }
    if operation == "cognition.step" {
        if keys
            .into_iter()
            .any(|k| k != COGNITION && baseline.get(k) != proposed.get(k))
        {
            return Err(Error::Invalid("invalid cognitive step"));
        }
    } else if matches!(operation, "subjective.patch" | "cognition.answer") {
        let actor = intent.payload["scope"].as_str().ok_or(Error::Missing)?;
        let generation = amount(&intent.payload["generation"])?;
        let root = format!("@subjective/{actor}/{generation}/");
        let graph = format!("{root}graph");
        let audit = format!("@engine/audit/{actor}/{generation}");
        let binding = format!("@engine/bindings/{actor}/{generation}");
        let legacy = format!("{root}audit");
        let old = private
            .get(&audit)
            .or_else(|| private.get(&legacy))
            .and_then(Value::as_object);
        let new = updated
            .get(&audit)
            .or_else(|| updated.get(&legacy))
            .and_then(Value::as_object)
            .ok_or(Error::Missing)?;
        if actor.is_empty()
            || actor.contains('/')
            || state["characters"].get(actor).is_none()
            || state["generations"][format!("character:{actor}")] != generation
            || !updated[&graph].is_object()
            || updated[&graph]["cognition_policy"] != "v2_scoped_fidelity"
            || keys.into_iter().any(|k| {
                k != &graph
                    && k != &audit
                    && k != COGNITION
                    && !(k == &binding
                        && operation == "subjective.patch"
                        && intent.payload.get("bind").is_some())
                    && baseline.get(k) != proposed.get(k)
            })
            || old.is_some_and(|links| links.iter().any(|(k, v)| new.get(k) != Some(v)))
        {
            return Err(Error::Invalid("invalid subjective publication"));
        }
    } else if keys.into_iter().any(|k| {
        (k.starts_with("@subjective/") || k.starts_with("@engine/audit/"))
            && baseline.get(k) != proposed.get(k)
    }) {
        return Err(Error::Invalid("protected subjective records"));
    }
    for (key, old) in baseline {
        if (journal_owned(key) || observation(key)) && proposed.get(key) != Some(old) {
            if !play || !observation(key) || !rehearsal(old, &updated[key], next) {
                return Err(Error::Invalid("event journal is engine-owned"));
            }
            rehearsed.push(key.clone());
        }
    }
    if proposed
        .keys()
        .any(|k| (journal_owned(k) || observation(k)) && !baseline.contains_key(k))
        || (!play && state["graph"]["events"] != next["graph"]["events"])
    {
        return Err(Error::Invalid("event journal is engine-owned"));
    }
    let old_turn = amount(&state["tracking"]["turn"])?;
    let now = amount(&state["world"]["elapsed_minutes"])?;
    let minutes = amount(&next["turn"]["minutes"])?;
    let draft = if matches!(operation, "play.matters" | "play.cognition")
        || intent.payload["protocol"] == "building/1"
    {
        &intent.payload["draft"]
    } else {
        &intent.payload
    };
    let pulse = play && draft.get("advance").is_some();
    let counted = play && !pulse;
    let requested = if counted {
        draft.get("minutes").map(amount).transpose()?.unwrap_or(0)
    } else {
        0
    };
    if minutes > requested
        || pulse != !next["turn"]["advance"].is_null()
        || outcome.summary["minutes"] != minutes
        || old_turn.checked_add(u64::from(counted)) != Some(amount(&next["tracking"]["turn"])?)
        || now.checked_add(minutes) != Some(amount(&next["world"]["elapsed_minutes"])?)
    {
        return Err(Error::Invalid("world clock mismatch"));
    }
    for (key, old) in state["generations"].as_object().ok_or(Error::Missing)? {
        if amount(&next["generations"][key])? < amount(old)? {
            return Err(Error::Invalid("generation went backwards"));
        }
    }
    // A host may update scope state and task records but never exchange a
    // pinned program for a different artifact in the middle of a turn.
    let meta = "scope/program/meta";
    let artifact = "scope/program/artifact";
    if private.get(meta).is_none()
        && updated
            .as_object()
            .ok_or(Error::Missing)?
            .keys()
            .any(|key| key.starts_with("scope/program/"))
    {
        return Err(Error::Invalid("unexpected program records"));
    }
    if private.get(meta).is_some() {
        let prefix = private[meta]["bindings"]["causal_prefix"] == true;
        let edits = match operation {
            "play.cognition" if prefix => match intent.payload["window"]["op"].as_str() {
                Some("suspend") => true,
                Some("resume") => false,
                _ => return Err(Error::Invalid("scope binding changed")),
            },
            "play" | "play.matters" => true,
            _ if prefix && private_step => false,
            _ => return Err(Error::Invalid("scope binding changed")),
        };
        if !edits
            && baseline
                .keys()
                .chain(proposed.keys())
                .any(|k| k.starts_with("scope/program/") && baseline.get(k) != proposed.get(k))
        {
            return Err(Error::Invalid("scope binding changed"));
        }
    }
    if private.get(artifact) != updated.get(artifact)
        || private.get(meta).is_some() != updated.get(meta).is_some()
        || (private.get(meta).is_some()
            && ["bindings", "programs_cid", "scopes"]
                .iter()
                .any(|&k| private[meta].get(k) != updated[meta].get(k)))
    {
        return Err(Error::Invalid("scope binding changed"));
    }
    Ok(rehearsed)
}
