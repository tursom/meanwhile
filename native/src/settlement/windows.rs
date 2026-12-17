//! A window is identified by its id, not by its position in the scheduler.
//! Each surviving lease ages once per publication, including other windows' work.
use super::{amount, COGNITION};
use crate::journal::activity::{self, Change};
use crate::{Error, Intent, Outcome, Result};
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, BTreeSet};

const INVALID: Error = Error::Invalid("invalid cognitive window");
const BARRIER: Error = Error::Invalid("modified cognitive barrier");
const RESPONSE: Error = Error::Invalid("invalid cognitive response");
const PROTECTED: Error = Error::Invalid("protected activity records");

type Windows<'a> = BTreeMap<&'a str, &'a Value>;

fn text(v: &Value) -> Result<&str> {
    v.as_str().filter(|s| !s.is_empty()).ok_or(INVALID)
}

fn index(record: &Value) -> Result<Windows<'_>> {
    let mut windows = Windows::new();
    let primary = &record["window"];
    if !primary.is_null() {
        windows.insert(text(&primary["id"])?, primary);
    }
    if let Some(parallel) = record.get("parallel") {
        for (id, window) in parallel.as_object().ok_or(INVALID)? {
            if primary.is_null()
                || text(&window["id"])? != id
                || windows.insert(id, window).is_some()
            {
                return Err(INVALID);
            }
        }
    }
    Ok(windows)
}

fn disjoint(windows: &Windows<'_>) -> Result<()> {
    let mut reads = BTreeSet::new();
    let mut writes = BTreeSet::new();
    for window in windows.values() {
        let cone = &window["cone"];
        let r = cone["reads"].as_array().ok_or(INVALID)?;
        let w = cone["writes"].as_array().ok_or(INVALID)?;
        // Check both sets before admitting this window's own read-modify-writes.
        for key in r {
            if writes.contains(text(key)?) {
                return Err(BARRIER);
            }
        }
        for key in w {
            let key = text(key)?;
            if reads.contains(key) || !writes.insert(key) {
                return Err(BARRIER);
            }
        }
        for key in r {
            reads.insert(text(key)?);
        }
    }
    Ok(())
}

fn same_except(old: &Value, new: &Value, allowed: &[&str]) -> Result<bool> {
    let a = old.as_object().ok_or(INVALID)?;
    let b = new.as_object().ok_or(INVALID)?;
    Ok(a.keys()
        .chain(b.keys())
        .all(|k| allowed.contains(&k.as_str()) || a.get(k) == b.get(k)))
}

fn answer(old: &Value, new: &Value, stamp: &Value) -> Result<()> {
    let actor = stamp["scope"].as_str().ok_or(RESPONSE)?;
    let issued = old["tasks"].as_array().ok_or(RESPONSE)?;
    let prior = old["answers"].as_object().ok_or(RESPONSE)?;
    let answers = new["answers"].as_object().ok_or(RESPONSE)?;
    let status = if answers.len() == issued.len() {
        "resolved"
    } else {
        "suspended"
    };
    if old["status"] != "suspended"
        || !issued.iter().any(|t| {
            t["scope"] == actor
                && t["gen"] == stamp["generation"]
                && t["epoch"] == stamp["epoch"]
                && t["blocking_mode"] == "must_complete"
        })
        || prior.contains_key(actor)
        || answers.len() != prior.len() + 1
        || !new["answers"][actor].is_array()
        || prior.iter().any(|(k, v)| answers.get(k) != Some(v))
        || new["status"] != status
    {
        return Err(RESPONSE);
    }
    Ok(())
}

fn opened(window: &Value, command: &Value, next: &Value) -> Result<()> {
    let tasks = window["tasks"].as_array().ok_or(INVALID)?;
    if window["status"] != "suspended"
        || window["serial"] != 0
        || !window["answers"].as_object().is_some_and(|a| a.is_empty())
        || !window["anchor"].is_u64()
        || !window["tail"].is_array()
        || !(1..=16).contains(&tasks.len())
        || command.get("cone").is_some_and(|c| *c != window["cone"])
    {
        return Err(INVALID);
    }
    // Activity discovery has its own exact one-task check in activity::validate.
    if command["op"] == "suspend" {
        let order = command["order"].as_array().ok_or(INVALID)?;
        if window["at"] != next["world"]["elapsed_minutes"]
            || window["tail"] != command["tail"]
            || order.len() != tasks.len()
        {
            return Err(INVALID);
        }
        let mut seen = BTreeSet::new();
        for (task, actor) in tasks.iter().zip(order) {
            let who = text(actor)?;
            if !seen.insert(who)
                || next["controlled_id"] == who
                || task["scope"] != who
                || task["blocking_mode"] != "must_complete"
                || task["cause"] != "interaction"
                || !task["gen"].is_u64()
                || task["gen"] != next["generations"][format!("character:{who}")]
                || !task["epoch"].is_string()
                || task["epoch"] != command["epochs"][who]
            {
                return Err(INVALID);
            }
        }
    }
    Ok(())
}

fn transition<'a>(
    intent: &Intent,
    op: Option<&str>,
    old: &'a Value,
    new: &'a Value,
    next: &Value,
) -> Result<(&'a Value, &'a Value)> {
    let before = index(old)?;
    let after = index(new)?;
    let command = &intent.payload["window"];
    let adding =
        op == Some("suspend") || (op == Some("activity") && !command["discovery"].is_null());
    let removed = if op == Some("resume") {
        Some(text(&command["id"])?)
    } else {
        None
    };
    let selected = if intent.kind == "cognition.answer" {
        let id = command.as_str().ok_or(RESPONSE)?;
        if !before.contains_key(id)
            || !after.contains_key(id)
            || !same_except(old, new, &["window", "parallel"])?
        {
            return Err(RESPONSE);
        }
        Some(id)
    } else {
        None
    };
    let resumed = match removed {
        Some(id) => *before
            .get(id)
            .filter(|w| w["status"] == "resolved")
            .ok_or(Error::Invalid("missing or unresolved cognitive window"))?,
        None => &Value::Null,
    };
    let created = if adding {
        let id = text(&command["id"])?;
        if before.contains_key(id) || old["resumes"].get(id).is_some() {
            return Err(INVALID);
        }
        let window = *after.get(id).ok_or(INVALID)?;
        opened(window, command, next)?;
        window
    } else {
        &Value::Null
    };
    let primary = if before.is_empty() {
        &created["id"]
    } else if removed.is_some() && old["window"]["id"] == resumed["id"] {
        old["parallel"]
            .as_object()
            .and_then(|m| m.values().next())
            .map_or(&Value::Null, |w| &w["id"])
    } else {
        &old["window"]["id"]
    };
    if new["window"]["id"] != *primary
        || after.len() + usize::from(removed.is_some()) != before.len() + usize::from(adding)
    {
        return Err(BARRIER);
    }
    for (id, prior) in before {
        if Some(id) == removed {
            continue;
        }
        let current = after.get(id).ok_or(BARRIER)?;
        let allowed: &[&str] = if Some(id) == selected {
            answer(prior, current, &intent.payload)?;
            &["serial", "answers", "status"]
        } else {
            &["serial"]
        };
        if amount(&prior["serial"])?.checked_add(1) != Some(amount(&current["serial"])?)
            || !same_except(prior, current, allowed)?
        {
            return Err(BARRIER);
        }
    }
    disjoint(&after)?;
    Ok((resumed, created))
}

fn activity_change(
    old: &Value,
    new: &Value,
    state: &Value,
    next: &Value,
    now: u64,
    end: u64,
    change: Change<'_>,
) -> Result<()> {
    // Keep the physical clocks intact for the normal settlement invariants.
    let mut before = state.clone();
    let mut after = next.clone();
    before["world"]["elapsed_minutes"] = now.into();
    after["world"]["elapsed_minutes"] = end.into();
    activity::validate(&old["activity"], &new["activity"], &before, &after, change)
}

fn touches_activity(window: &Value) -> bool {
    window["answers"].as_object().is_some_and(|answers| {
        answers.values().any(|attempts| {
            attempts.as_array().is_some_and(|list| {
                list.iter().any(|a| {
                    matches!(
                        a["operation"].as_str(),
                        Some("activity.Start" | "activity.Decide")
                    )
                })
            })
        })
    })
}

fn history(intent: &Intent, old: &Value, new: &Value, resumed: &Value) -> Result<()> {
    let command = &intent.payload["window"];
    let id = text(&resumed["id"])?;
    // A fork starts at revision zero and can inherit a nonzero window serial.
    let revision = i64::try_from(
        i128::from(intent.expected.revision) - i128::from(amount(&resumed["serial"])?),
    )
    .map_err(|_| BARRIER)?;
    let mut resumes = old
        .get("resumes")
        .cloned()
        .unwrap_or_else(|| serde_json::json!({}));
    let prior = resumes
        .as_object_mut()
        .ok_or(BARRIER)?
        .insert(id.into(), revision.into());
    if prior.is_some()
        || command["revision"] != revision
        || new["last_resume"]["id"] != id
        || new["last_resume"]["revision"] != revision
        || new["resumes"] != resumes
    {
        return Err(BARRIER);
    }
    Ok(())
}

fn waits(old: &Value, new: &Value, op: &str, command: &Value) -> Result<()> {
    let mut expected = old
        .get("parked")
        .cloned()
        .unwrap_or_else(|| Value::Array(vec![]));
    let rows = expected.as_array_mut().ok_or(BARRIER)?;
    match op {
        "resume" => {
            for row in rows {
                row.get_mut("on")
                    .and_then(Value::as_array_mut)
                    .ok_or(BARRIER)?
                    .retain(|id| *id != command["id"]);
            }
        }
        "activity" => {
            let at = amount(&command["at"])?;
            rows.retain(|row| row["at"].as_u64().is_some_and(|t| t > at));
        }
        _ => (),
    }
    if (new.get("parked").is_some() || old.get("parked").is_some()) && new["parked"] != expected {
        return Err(BARRIER);
    }
    Ok(())
}

pub(super) fn validate(
    intent: &Intent,
    state: &Value,
    private: &Value,
    outcome: &Outcome,
    play: bool,
) -> Result<()> {
    let kind = intent.kind.as_str();
    let old = &private[COGNITION];
    let new = &outcome.private[COGNITION];
    let next = &outcome.state;
    let world = amount(&state["world"]["elapsed_minutes"])?;
    let end = amount(&next["world"]["elapsed_minutes"])?;
    let common = old
        .get("activity_at")
        .map(amount)
        .transpose()?
        .unwrap_or(0)
        .max(world);
    let mut clock = common;
    if let Some(entities) = old["activity"]["entities"].as_object() {
        for activity in entities.values() {
            clock = clock.max(amount(&activity["committed_until"])?);
        }
    }
    let suspended = !old["window"].is_null();
    let queued = old["future"].as_array().is_some_and(|q| !q.is_empty());
    let parked = old["parked"].as_array().is_some_and(|q| !q.is_empty());
    let active = activity::ongoing(&old["activity"]);
    if !matches!(
        kind,
        "play.cognition" | "cognition.answer" | "cognition.step"
    ) {
        let patch = kind == "subjective.patch";
        let adjust = patch && intent.payload["adjust"].is_object();
        let consume = patch && intent.payload["consume_ready"] == true;
        if suspended
            || (play && (queued || parked || clock > world))
            || (!adjust && !consume && private.get(COGNITION) != outcome.private.get(COGNITION))
        {
            return Err(Error::Invalid(
                "pending cognition or protected execution state",
            ));
        }
        if play && active {
            return Err(Error::Invalid("active activity requires a horizon"));
        }
        if consume || adjust {
            let actor = intent.payload["scope"].as_str().ok_or(Error::Missing)?;
            let generation = amount(&intent.payload["generation"])?;
            let mut expected = old.clone();
            if adjust {
                activity_change(old, new, state, next, clock, clock, Change::Adjust(actor))?;
                expected["activity"] = intent.payload["adjust"].clone();
            }
            if (consume
                && expected["ready"]
                    .as_object_mut()
                    .ok_or(Error::Missing)?
                    .remove(&format!("@subjective/{actor}/{generation}/"))
                    .is_none())
                || expected != *new
            {
                return Err(Error::Invalid("invalid cognitive subscription"));
            }
        }
        return Ok(());
    }

    if new.get("window").is_none()
        || new.get("parked").is_some_and(|p| !p.is_array())
        || new.get("resumes").is_some_and(|r| !r.is_object())
    {
        return Err(INVALID);
    }
    let command = &intent.payload["window"];
    let op = if kind == "play.cognition" {
        Some(text(&command["op"])?)
    } else {
        None
    };
    let (resumed, created) = transition(intent, op, old, new, next)?;
    let changed = old.get("activity") != new.get("activity");
    if (op != Some("activity") && old.get("activity_at") != new.get("activity_at"))
        || (changed && !matches!(op, Some("activity" | "resume")))
    {
        return Err(PROTECTED);
    }
    if op != Some("resume")
        && ["feedback", "last_resume", "resumes"]
            .iter()
            .any(|&k| old.get(k) != new.get(k))
    {
        return Err(BARRIER);
    }
    if kind == "cognition.step" {
        // The trusted step pins the whole canonical scheduler record, including
        // parked work. A matching digest does not authorize a barrier rewrite.
        let digest = Sha256::digest(serde_json::to_vec(new)?);
        if intent.payload["digest"] != format!("sha256:{digest:x}") {
            return Err(BARRIER);
        }
    }
    let Some(op) = op else {
        return Ok(());
    };
    waits(old, new, op, command)?;
    if end != world
        && (suspended
            || op == "resume"
            || ((active || clock > world || parked) && !matches!(op, "activity" | "sync")))
    {
        return Err(Error::Invalid("active activity requires a horizon"));
    }
    if (op != "release"
        && old["future"] != new["future"]
        && !(old.get("future").is_none() && new["future"].as_array().is_some_and(Vec::is_empty)))
        || ["local", "ready"]
            .iter()
            .any(|&k| old.get(k).is_some() && old[k] != new[k])
    {
        return Err(BARRIER);
    }
    match op {
        "suspend" if !queued => (),
        "activity" if !queued => {
            let at = amount(&command["at"])?;
            let cursor = new.get("activity_at").map(amount).transpose()?;
            let selected = command.get("selected");
            let start = if let Some(key) = selected {
                let a = &old["activity"]["entities"][text(key)?];
                if a["status"] != "active"
                    || end != world
                    || old["activity_at"] != new["activity_at"]
                {
                    return Err(PROTECTED);
                }
                amount(&a["committed_until"])?
            } else {
                if clock != common {
                    return Err(PROTECTED);
                }
                common
            };
            if command["activity"] != new["activity"]
                || (selected.is_none() && cursor.unwrap_or(end) != at)
                || (cursor.is_none() && old.get("activity_at").is_some())
                || (selected.is_none() && !suspended && at != end)
                || (old["activity"].is_null() && at != world)
            {
                return Err(PROTECTED);
            }
            activity_change(
                old,
                new,
                state,
                next,
                start,
                at,
                Change::Tick {
                    command,
                    window: created,
                },
            )?;
        }
        "resume" => {
            history(intent, old, new, resumed)?;
            let discovery = resumed["tasks"]
                .as_array()
                .is_some_and(|tasks| tasks.iter().any(|t| t["cause"] == "discovery"));
            if resumed["at"] != if discovery { clock } else { world }
                || command
                    .get("activity")
                    .is_some_and(|book| *book != new["activity"])
            {
                return Err(PROTECTED);
            }
            if changed || touches_activity(resumed) || discovery {
                if command["activity"] != new["activity"] {
                    return Err(PROTECTED);
                }
                activity_change(old, new, state, next, clock, clock, Change::Resume(resumed))?;
            }
        }
        "sync"
            if !suspended
                && !queued
                && clock > world
                && end == clock
                && !old["activity"].is_null()
                && command.get("at").is_none_or(|at| *at == clock) =>
        {
            for activity in old["activity"]["entities"]
                .as_object()
                .ok_or(PROTECTED)?
                .values()
            {
                if matches!(activity["status"].as_str(), Some("active" | "paused"))
                    && activity["committed_until"] != clock
                {
                    return Err(PROTECTED);
                }
            }
        }
        "release" if !suspended && queued && !active && clock == world => {
            let events = old["future"].as_array().ok_or(INVALID)?;
            if events[0]["at"] != end
                || new["future"].as_array().map(Vec::as_slice) != Some(&events[1..])
            {
                return Err(BARRIER);
            }
        }
        _ => return Err(Error::Invalid("missing or unresolved cognitive window")),
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::settlement::{self, MANIFEST};
    use serde_json::json;

    fn window(id: &str) -> Value {
        json!({"id":id,"at":10,"anchor":5,"serial":0,"status":"suspended","answers":{},"tail":[],
            "cone":{"reads":["shared"],"writes":[id]},"tasks":[{"scope":id,"gen":1,"epoch":"e",
                "blocking_mode":"must_complete","cause":"interaction"}]})
    }

    fn records(w: Value) -> Value {
        json!({(MANIFEST):crate::journal::layers::FORMAT,(COGNITION):{"window":w,"future":[]},
            "@subjective/b/1/graph":{"cognition_policy":"v2_scoped_fidelity"},"@engine/audit/b/1":{}})
    }

    fn check(kind: &str, payload: Value, old: &Value, new: &Value, minutes: u64) -> Result<()> {
        let play = kind.starts_with("play");
        let intent = Intent {
            kind: kind.into(),
            payload,
            branch: "main".into(),
            request_id: "r".into(),
            expected: crate::Position {
                head: 9,
                revision: 9,
            },
        };
        let state = json!({"world":{"elapsed_minutes":10},"tracking":{"turn":1},
            "generations":{"character:a":1,"character:b":1},"characters":{"a":{},"b":{}}});
        let mut next = state.clone();
        next["world"]["elapsed_minutes"] = (10 + minutes).into();
        next["tracking"]["turn"] = (1 + u64::from(play)).into();
        next["turn"] = json!({"minutes":minutes});
        let outcome = Outcome {
            state: next,
            private: new.clone(),
            result: json!({}),
            summary: json!({"minutes":minutes}),
            journal: play.then(|| {
                serde_json::from_value(json!({"channel":[0,0],"deliveries":[],"events":[]}))
                    .unwrap()
            }),
        };
        settlement::validate(&intent, &state, old, &outcome, false).map(|_| ())
    }

    fn play(command: Value, old: &Value, new: &Value, minutes: u64) -> Result<()> {
        check(
            "play.cognition",
            json!({"window":command,"draft":{"minutes":minutes}}),
            old,
            new,
            minutes,
        )
    }

    #[test]
    fn parallel_suspend_checks_both_directions_and_the_program_pin() {
        let command = json!({"op":"suspend","id":"b","order":["b"],"tail":[],"epochs":{"b":"e"}});
        let mut old = records(window("a"));
        old["scope/program/meta"] = json!({"bindings":{"causal_prefix":true}});
        let mut new = old.clone();
        new["scope/program/exec"] = json!({"cursor":2});
        new[COGNITION]["window"]["serial"] = 1.into();
        new[COGNITION]["parallel"] = json!({"b":window("b")});
        let admit = |new: &Value| play(command.clone(), &old, new, 0);
        admit(&new).unwrap();
        for (field, key) in [("writes", "a"), ("reads", "a"), ("writes", "shared")] {
            let mut bad = new.clone();
            bad[COGNITION]["parallel"]["b"]["cone"][field] = json!([key]);
            assert!(admit(&bad).is_err());
        }
        new[COGNITION]["window"]["serial"] = 0.into();
        assert!(admit(&new).is_err());
        new[COGNITION]["window"]["serial"] = 1.into();
        old["scope/program/meta"]["bindings"]["causal_prefix"] = false.into();
        new["scope/program/meta"] = old["scope/program/meta"].clone();
        assert!(play(command, &old, &new, 0).is_err());
    }

    #[test]
    fn bound_resume_can_only_release_its_own_wait_and_cannot_edit_the_program() {
        let mut old = records(window("a"));
        old["scope/program/meta"] = json!({"bindings":{"causal_prefix":true}});
        old["scope/program/content/a"] = json!([1, {}]);
        let r = &mut old[COGNITION];
        r["window"]["status"] = "resolved".into();
        r["window"]["answers"] = json!({"a":[]});
        r["parallel"] = json!({"b":window("b"),"c":window("c")});
        r["parked"] = json!([{"at":15,"on":["a","c"]}]);
        let mut new = old.clone();
        let r = &mut new[COGNITION];
        r["window"] = r["parallel"]["b"].take();
        r["parallel"].as_object_mut().unwrap().remove("b");
        r["window"]["serial"] = 1.into();
        r["parallel"]["c"]["serial"] = 1.into();
        r["parked"][0]["on"] = json!(["c"]);
        r["last_resume"] = json!({"id":"a","revision":9});
        r["resumes"] = json!({"a":9});
        let resume = |new: &Value| play(json!({"op":"resume","id":"a","revision":9}), &old, new, 0);
        resume(&new).unwrap();
        let mut bad = new.clone();
        bad["scope/program/content/a"][1] = json!({"forged":true});
        assert!(matches!(
            resume(&bad),
            Err(Error::Invalid("scope binding changed"))
        ));
        new[COGNITION]["parked"] = json!([]);
        assert!(resume(&new).is_err());
    }

    #[test]
    fn answer_is_local_even_when_other_windows_age() {
        let mut old = records(window("a"));
        old[COGNITION]["parallel"] = json!({"b":window("b")});
        old[COGNITION]["parallel"]["b"]["tasks"]
            .as_array_mut()
            .unwrap()
            .push(json!({"scope":"c"}));
        let mut new = old.clone();
        new[COGNITION]["window"]["serial"] = 1.into();
        new[COGNITION]["parallel"]["b"]["serial"] = 1.into();
        new[COGNITION]["parallel"]["b"]["answers"] = json!({"b":[]});
        let submit = |new: &Value| {
            check(
                "cognition.answer",
                json!({"scope":"b","generation":1,"epoch":"e","window":"b"}),
                &old,
                new,
                0,
            )
        };
        submit(&new).unwrap();
        for (key, value) in [("status", json!("resolved")), ("answers", json!({"c":[]}))] {
            let mut bad = new.clone();
            bad[COGNITION]["parallel"]["b"][key] = value;
            assert!(matches!(
                submit(&bad),
                Err(Error::Invalid("invalid cognitive response"))
            ));
        }
        new[COGNITION]["window"]["cone"]["writes"] = json!([]);
        assert!(submit(&new).is_err());
    }

    #[test]
    fn step_hash_cannot_authorize_removing_a_window_or_editing_bound_state() {
        let mut old = records(window("a"));
        old["scope/program/meta"] = json!({"bindings":{"causal_prefix":true}});
        old[COGNITION]["parallel"] = json!({"b":window("b")});
        let mut new = old.clone();
        new[COGNITION]["window"]["serial"] = 1.into();
        new[COGNITION]["parallel"]["b"]["serial"] = 1.into();
        let step = |new: &Value| {
            let hash = Sha256::digest(serde_json::to_vec(&new[COGNITION]).unwrap());
            check(
                "cognition.step",
                json!({"digest":format!("sha256:{hash:x}")}),
                &old,
                new,
                0,
            )
        };
        step(&new).unwrap();
        assert!(check("cognition.step", json!({"digest":"stale"}), &old, &new, 0).is_err());
        let mut bad = new.clone();
        bad["scope/program/exec"] = json!({});
        assert!(step(&bad).is_err());
        new[COGNITION]["parallel"] = json!({});
        assert!(step(&new).is_err());
    }

    #[test]
    fn local_discovery_resume_and_sync_use_separate_clocks() {
        let mut old = records(window("a"));
        old[COGNITION]["activity_at"] = 11.into();
        old[COGNITION]["activity"] = json!({"spec":{"claims":{"work":[]}},"config":{},"resources":{},
            "events":[],"locks":{},"signals":{},"next":2,"entities":{"work":{
                "actor":"b","gen":1,"kind":"work","status":"active","started_at":10,"committed_until":11,
                "completed_checkpoints":[],"plan":{"locks":[],"deadline":15,
                    "checkpoints":[{"stage":"one","at":12},{"stage":"two","at":14}]}}}});
        let mut tick = old.clone();
        let r = &mut tick[COGNITION];
        r["activity_at"] = 12.into();
        r["window"]["serial"] = 1.into();
        let a = &mut r["activity"]["entities"]["work"];
        a["status"] = "paused".into();
        a["committed_until"] = 12.into();
        a["completed_checkpoints"] = json!([{"stage":"one","at":12},{"stage":"found","at":12}]);
        a["plan"]["checkpoints"] = json!([{"stage":"two","at":14}]);
        r["parallel"] = json!({"b":window("b")});
        r["parallel"]["b"]["tasks"][0]["cause"] = "discovery".into();
        r["parallel"]["b"]["at"] = 12.into();
        let command = json!({"op":"activity","at":12,"activity":r["activity"],"id":"b","discovery":"b","epoch":"e"});
        play(command.clone(), &old, &tick, 0).unwrap();
        assert!(play(command, &old, &tick, 2).is_err());
        let r = &mut tick[COGNITION];
        r["window"]["status"] = "resolved".into();
        r["window"]["answers"] = json!({"a":[]});
        r["parallel"]["b"]["status"] = "resolved".into();
        r["parallel"]["b"]["answers"] =
            json!({"b":[{"operation":"activity.Decide","arguments":{"choice":"continue"}}]});
        let mut conversation = tick.clone();
        let r = &mut conversation[COGNITION];
        r["window"] = r["parallel"]["b"].take();
        r["window"]["serial"] = 1.into();
        r["parallel"] = json!({});
        r["last_resume"] = json!({"id":"a","revision":8});
        r["resumes"] = json!({"a":8});
        let cmd = json!({"op":"resume","id":"a","revision":8,"activity":r["activity"]});
        play(cmd, &tick, &conversation, 0).unwrap();
        let mut decision = tick.clone();
        let r = &mut decision[COGNITION];
        r["window"]["serial"] = 2.into();
        r["parallel"] = json!({});
        r["last_resume"] = json!({"id":"b","revision":9});
        r["resumes"] = json!({"b":9});
        r["activity"]["entities"]["work"]["status"] = "active".into();
        let cmd = json!({"op":"resume","id":"b","revision":9,"activity":r["activity"]});
        play(cmd, &tick, &decision, 0).unwrap();
        let sync = json!({"op":"sync"});
        assert!(play(sync.clone(), &decision, &decision, 2).is_err());
        decision[COGNITION]["window"] = Value::Null;
        assert!(play(sync.clone(), &decision, &decision, 1).is_err());
        play(sync, &decision, &decision, 2).unwrap();
    }
}
