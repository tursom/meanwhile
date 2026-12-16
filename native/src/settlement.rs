//! Invariants common to all trusted story hosts. Low-level graph stores do not
//! have a story manifest and use the generic transaction contract instead.
use crate::{Error, Intent, Outcome, Result};
use serde_json::Value;

pub const MANIFEST: &str = "@scope/manifest";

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
) -> Result<()> {
    if private.get(MANIFEST).is_none() {
        return Ok(());
    }
    let next = &outcome.state;
    let updated = &outcome.private;
    if private[MANIFEST] != "meanwhile.scopes/1"
        || updated[MANIFEST] != private[MANIFEST]
        || ["story_id", "world_id", "schema_version"]
            .iter()
            .any(|&key| state[key] != next[key])
    {
        return Err(Error::Invalid("world identity changed"));
    }
    let play = match intent.kind.as_str() {
        "play" => true,
        "author.preview" if preview => false,
        "author.apply" if !preview => false,
        "visit" | "depart" | "control" | "evolution.upgrade" => false,
        _ => return Err(Error::Invalid("unknown story operation")),
    };
    if play != outcome.journal.is_some() {
        return Err(Error::Invalid("missing or unexpected journal"));
    }
    let old_turn = amount(&state["tracking"]["turn"])?;
    let now = amount(&state["world"]["elapsed_minutes"])?;
    let minutes = amount(&next["turn"]["minutes"])?;
    let draft = if intent.payload["protocol"] == "building/1" {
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
    if private.get(artifact) != updated.get(artifact)
        || private.get(meta).is_some() != updated.get(meta).is_some()
        || (private.get(meta).is_some()
            && (!play
                || ["bindings", "programs_cid", "scopes"]
                    .iter()
                    .any(|&k| private[meta][k] != updated[meta][k])))
    {
        return Err(Error::Invalid("scope binding changed"));
    }
    Ok(())
}
