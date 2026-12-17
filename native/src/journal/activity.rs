//! Verify the host's activity book against its installed contract and the
//! previous world. The proposed command and outcome are not independent proof.
use super::{increment, number, object};
use crate::{Error, Result};
use serde_json::{json, Value};
use std::collections::{BTreeMap, BTreeSet};

const INVALID: Error = Error::Invalid("invalid activity transition");

fn require(ok: bool) -> Result<()> {
    ok.then_some(()).ok_or(INVALID)
}

fn fields(v: &Value, keys: &[&str]) -> Result<()> {
    require(object(v)?.len() == keys.len() && keys.iter().all(|&k| v.get(k).is_some()))
}

fn rows(v: &Value) -> Result<&[Value]> {
    v.as_array().map(Vec::as_slice).ok_or(INVALID)
}

fn text(v: &Value) -> Result<&str> {
    v.as_str().filter(|s| !s.trim().is_empty()).ok_or(INVALID)
}

fn bare(s: &str) -> bool {
    !s.trim().is_empty() && !s.contains(['/', ':', '$'])
}

fn live(a: &Value) -> bool {
    matches!(a["status"].as_str(), Some("active" | "paused"))
}

pub(crate) fn ongoing(book: &Value) -> bool {
    book["locks"].as_object().is_some_and(|m| !m.is_empty())
        || book["events"].as_array().is_some_and(|v| !v.is_empty())
        || book["entities"]
            .as_object()
            .is_some_and(|m| m.values().any(live))
}

fn person<'a>(state: &'a Value, who: &str, gen: &Value) -> Result<&'a Value> {
    require(
        bare(who) && number(gen)? > 0 && state["generations"][format!("character:{who}")] == *gen,
    )?;
    let p = &state["characters"][who];
    object(p)?;
    Ok(p)
}

fn capable(p: &Value, capability: &str) -> Result<bool> {
    Ok(rows(&p["capabilities"])?.iter().any(|c| c == capability))
}

fn scene<'a>(state: &Value, p: &'a Value) -> Result<&'a str> {
    let room = text(&p["spatial"]["scene"])?;
    require(bare(room) && state["scenes"][room].is_object())?;
    Ok(room)
}

// Follow physical containment, never an observation grant or another carrier.
fn accessible<'a>(state: &'a Value, who: &str, mut item: &'a str) -> Result<()> {
    let mut seen = BTreeSet::new();
    loop {
        require(seen.insert(item) && state["items"][item].is_object())?;
        let loc = &state["items"][item]["location"];
        let mut held = false;
        for (owner, p) in object(&state["characters"])? {
            if let Some(inventory) = p.get("inventory") {
                for entry in rows(inventory)? {
                    if entry == item {
                        require(!held && owner == who && loc.is_null())?;
                        held = true;
                    }
                }
            }
        }
        if held {
            return Ok(());
        }
        if loc["target"].is_null() {
            return require(loc["scene"] == scene(state, &state["characters"][who])?);
        }
        require(loc["scene"].is_null())?;
        item = text(&loc["target"])?;
    }
}

fn install(book: &Value, state: &Value, now: u64) -> Result<()> {
    let spec = &book["spec"];
    fields(spec, &["id", "claims", "signals"])?;
    text(&spec["id"])?;
    object(&book["config"])?;
    for (kind, claims) in object(&spec["claims"])? {
        require(bare(kind))?;
        let mut seen = BTreeSet::new();
        for claim in rows(claims)? {
            let key = text(&claim["key"])?;
            require(seen.insert(key) && matches!(text(&claim["mode"])?, "exclusive" | "shared"))?;
            if let Some(slot) = key.strip_prefix("character:$actor/") {
                fields(claim, &["key", "mode", "capability"])?;
                require(bare(slot))?;
                text(&claim["capability"])?;
            } else {
                fields(claim, &["key", "mode"])?;
                if let Some(resource) = key.strip_prefix("scene:") {
                    let (room, slot) = resource.split_once('/').ok_or(INVALID)?;
                    require(bare(room) && bare(slot) && state["scenes"][room].is_object())?;
                } else {
                    let item = key.strip_prefix("item:").ok_or(INVALID)?;
                    require(bare(item) && state["items"][item].is_object())?;
                }
            }
        }
    }
    for (name, signal) in object(&spec["signals"])? {
        fields(signal, &["channel", "levels"])?;
        require(
            !name.trim().is_empty()
                && matches!(
                    text(&signal["channel"])?,
                    "self" | "sound" | "sight" | "smell"
                ),
        )?;
        let levels = rows(&signal["levels"])?;
        require(levels.is_empty() || levels == ["low", "high"])?;
    }
    let mut last = now;
    for event in rows(&book["events"])? {
        let at = number(&event["at"])?;
        require(at > now && at >= last)?;
        text(&event["kind"])?;
        if let Some(actor) = event.get("actor") {
            require(state["characters"][text(actor)?].is_object())?;
        }
        last = at;
    }
    for (name, value) in object(&book["resources"])? {
        require(!name.trim().is_empty())?;
        number(value)?;
    }
    require(
        book["next"] == 1
            && ["locks", "entities", "signals"]
                .iter()
                .all(|&k| book[k] == json!({})),
    )
}

fn claims(book: &Value, state: &Value) -> Result<()> {
    let mut locks = json!({});
    let mut owners = BTreeSet::new();
    for (id, a) in object(&book["entities"])? {
        let who = text(&a["actor"])?;
        let kind = text(&a["kind"])?;
        let claims = rows(&book["spec"]["claims"][kind])?;
        let keys = rows(&a["plan"]["locks"])?;
        require(keys.len() == claims.len())?;
        let owner = if live(a) {
            require(owners.insert(who))?;
            Some(person(state, who, &a["gen"])?)
        } else {
            None
        };
        for (claim, key) in claims.iter().zip(keys) {
            let template = text(&claim["key"])?;
            let key = text(key)?;
            require(key == template.replace("$actor", who))?;
            let Some(p) = owner else { continue };
            if let Some(resource) = key.strip_prefix("scene:") {
                require(resource.split_once('/').ok_or(INVALID)?.0 == scene(state, p)?)?;
            } else if let Some(item) = key.strip_prefix("item:") {
                accessible(state, who, item)?;
            } else {
                require(capable(p, text(&claim["capability"])?)?)?;
            }
            if claim["mode"] == "exclusive" {
                require(locks[key].is_null())?;
                locks[key] = json!(id);
            } else {
                if locks[key].is_null() {
                    locks[key] = json!([]);
                }
                locks[key].as_array_mut().ok_or(INVALID)?.push(json!(id));
            }
        }
    }
    // Explicit order even when another crate enables serde_json/preserve_order.
    for lock in locks.as_object_mut().ok_or(INVALID)?.values_mut() {
        if let Some(ids) = lock.as_array_mut() {
            ids.sort_unstable_by(|a, b| a.as_str().cmp(&b.as_str()));
        }
    }
    require(book["locks"] == locks)
}

fn checkpoints(a: &Value) -> Result<&[Value]> {
    rows(&a["plan"]["checkpoints"])
}

fn history(a: &Value) -> Result<&[Value]> {
    rows(&a["completed_checkpoints"])
}

fn timeline(a: &Value, end: u64) -> Result<()> {
    fields(
        a,
        &[
            "actor",
            "gen",
            "kind",
            "status",
            "started_at",
            "committed_until",
            "completed_checkpoints",
            "plan",
        ],
    )?;
    let plan = &a["plan"];
    if let Some(level) = plan.get("amplitude") {
        fields(plan, &["locks", "deadline", "amplitude", "checkpoints"])?;
        require(matches!(text(level)?, "low" | "high"))?;
    } else {
        fields(plan, &["locks", "deadline", "checkpoints"])?;
    }
    let pending = checkpoints(a)?;
    let committed = number(&a["committed_until"])?;
    let start = number(&a["started_at"])?;
    let deadline = number(&a["plan"]["deadline"])?;
    require(start <= committed && committed == end && start < deadline && end <= deadline)?;
    if live(a) {
        require(!pending.is_empty() && end < deadline)?;
    } else {
        require(
            pending.is_empty()
                && matches!(text(&a["status"])?, "interrupted" | "completed" | "failed"),
        )?;
    }
    let mut seen = BTreeSet::new();
    let mut last = start;
    for (list, future) in [(history(a)?, false), (pending, true)] {
        for cp in list {
            fields(cp, &["at", "stage"])?;
            let at = number(&cp["at"])?;
            require(
                at > start
                    && (at > last || (!future && at == last))
                    && (at > end) == future
                    && seen.insert(text(&cp["stage"])?),
            )?;
            last = at;
        }
    }
    Ok(())
}

pub(crate) enum Change<'a> {
    Tick {
        command: &'a Value,
        window: &'a Value,
    },
    Resume(&'a Value),
    Adjust(&'a str),
}

#[derive(Default)]
struct Effects {
    participants: BTreeSet<String>,
    sources: BTreeSet<String>,
    executed: bool,
}

impl Effects {
    fn source(&mut self, state: &Value, who: &str) {
        if let Some(room) = state["characters"][who]["spatial"]["scene"].as_str() {
            self.sources.insert(room.to_owned());
        }
    }

    fn participant(&mut self, state: &Value, next: &Value, who: &str) {
        self.participants.insert(who.to_owned());
        self.source(state, who);
        self.source(next, who);
    }
}

// A tick can consume only the due prefix, never replace the remaining plan.
fn tick(prior: &Value, a: &Value, end: u64, event: bool) -> Result<bool> {
    require(prior["status"] == "active")?;
    let plan = checkpoints(prior)?;
    let first = number(&plan.first().ok_or(INVALID)?["at"])?;
    let deadline = number(&prior["plan"]["deadline"])?;
    require(end <= first && end <= deadline)?;
    let n = plan.iter().take_while(|cp| cp["at"] == end).count();
    let (due, rest) = plan.split_at(n);
    let added = history(a)?.strip_prefix(history(prior)?).ok_or(INVALID)?;
    let status = text(&a["status"])?;
    if status == "interrupted" && added.is_empty() {
        require(event || (end == deadline && due.is_empty()))?;
        return Ok(false);
    }
    let extra = added.strip_prefix(due).ok_or(INVALID)?;
    // A discovery is one same-minute marker on a committed checkpoint.
    // Its name belongs to the domain; the pending plan must remain intact.
    require(if status == "paused" {
        extra.len() == 1 && extra[0]["at"] == end
    } else {
        extra.is_empty()
    })?;
    match status {
        "active" | "paused" => {
            require(checkpoints(a)? == rest && (status == "active" || n > 0))?;
        }
        "completed" => require(rest.is_empty())?,
        "failed" => require(n > 0)?,
        "interrupted" => require(end == deadline && !rest.is_empty())?,
        _ => return Err(INVALID),
    }
    Ok(n > 0)
}

fn adjustment(prior: &Value, a: &Value) -> Result<()> {
    let before = checkpoints(prior)?;
    let after = checkpoints(a)?;
    require(
        prior["status"] == "active"
            && a["status"] == "active"
            && history(a)? == history(prior)?
            && a != prior
            && before.len() == after.len()
            && before
                .iter()
                .zip(after)
                .all(|(p, q)| p["stage"] == q["stage"]),
    )
}

fn resume(
    old: &Value,
    new: &Value,
    state: &Value,
    next: &Value,
    window: &Value,
    effects: &mut Effects,
) -> Result<()> {
    let now = number(&state["world"]["elapsed_minutes"])?;
    require(window["at"] == now && window["status"] == "resolved")?;
    let mut serial = number(&old["next"])?;
    let mut starts = BTreeMap::new();
    for (id, a) in object(&new["entities"])? {
        if old["entities"].get(id).is_none() {
            require(starts.insert(text(&a["actor"])?, (id, a)).is_none())?;
        }
    }
    let mut decisions = BTreeMap::new();
    for task in rows(&window["tasks"])? {
        let who = text(&task["scope"])?;
        let attempts = rows(&window["answers"][who])?;
        require(attempts.len() <= 1)?;
        let Some(attempt) = attempts.first() else {
            continue;
        };
        let args = &attempt["arguments"];
        match text(&attempt["operation"])? {
            "activity.Start" => {
                if let Some((id, a)) = starts.remove(who) {
                    let kind = text(&args["kind"])?;
                    require(
                        *id == format!("@activity/{kind}_{serial}")
                            && a["kind"] == kind
                            && a["gen"] == task["gen"]
                            && a["status"] == "active"
                            && a["started_at"] == now
                            && history(a)?.is_empty(),
                    )?;
                    require(
                        now.checked_add(number(&args["time_budget"])?)
                            == Some(number(&a["plan"]["deadline"])?),
                    )?;
                    serial = increment(serial)?;
                }
            }
            "activity.Decide" => {
                require(decisions.insert(who, text(&args["choice"])?).is_none())?;
            }
            _ => continue,
        }
        person(state, who, &task["gen"])?;
        person(next, who, &task["gen"])?;
        require(state["controlled_id"] != who && task["blocking_mode"] == "must_complete")?;
        effects.participant(state, next, who);
    }
    require(starts.is_empty() && new["next"] == serial)?;
    for (id, prior) in object(&old["entities"])? {
        let a = &new["entities"][id];
        if prior["status"] == "paused" {
            let choice = decisions.remove(text(&prior["actor"])?).ok_or(INVALID)?;
            require(history(prior)? == history(a)?)?;
            match choice {
                "continue" => {
                    require(a["status"] == "active" && checkpoints(a)? == checkpoints(prior)?)?
                }
                "stop" => require(a["status"] == "interrupted")?,
                _ => return Err(INVALID),
            }
        } else {
            require(a == prior)?;
        }
    }
    require(decisions.is_empty())
}

fn discovery(command: &Value, window: &Value, paused: Option<&Value>, end: u64) -> Result<()> {
    let Some(a) = paused else {
        return require(command["discovery"].is_null() && window.is_null());
    };
    let [task] = rows(&window["tasks"])? else {
        return Err(INVALID);
    };
    require(
        command["discovery"] == a["actor"]
            && window["id"] == command["id"]
            && window["at"] == end
            && window["status"] == "suspended"
            && window["serial"] == 0
            && window["answers"] == json!({})
            && window["tail"] == json!([])
            && task["scope"] == a["actor"]
            && task["gen"] == a["gen"]
            && task["epoch"] == command["epoch"]
            && task["cause"] == "discovery"
            && task["blocking_mode"] == "must_complete",
    )
}

fn resources(old: &Value, new: &Value, executed: bool) -> Result<()> {
    require(object(old)?.len() == object(new)?.len())?;
    for (key, v) in object(old)? {
        let before = number(v)?;
        let after = number(&new[key])?;
        require(before == after || (executed && after < before))?;
    }
    Ok(())
}

// Built-in sound routing uses only bidirectional core.Passage arcs. Let the
// native graph implementation handle closed doors, attenuation and path ties.
pub(super) fn sound(state: &Value, source: &str) -> Result<BTreeMap<String, f64>> {
    let mut arcs = Vec::new();
    for (id, door) in object(&state["passages"])? {
        let a = format!("scene:{}", text(&door["a"])?);
        let b = format!("scene:{}", text(&door["b"])?);
        let edge = json!({"type":"core.Passage", "id":id});
        arcs.push(json!([a, b, edge, true]));
        arcs.push(json!([b, a, edge, true]));
    }
    let origin = format!("scene:{source}");
    let hits = crate::world_graph::run(&json!({
        "op":"search", "name":"sound", "source":origin, "reach":2,
        "graph":{"arcs":arcs,"incoming":[],"types":{(origin):"core.Scene"},"doors":state["passages"]}
    })).map_err(|_| INVALID)?;
    rows(&hits["hits"])?
        .iter()
        .map(|hit| {
            let room = text(&hit[0])?.strip_prefix("scene:").ok_or(INVALID)?;
            Ok((room.to_owned(), hit[2].as_f64().ok_or(INVALID)?))
        })
        .collect()
}

fn signals(old: &Value, new: &Value, next: &Value, end: u64, effects: &Effects) -> Result<()> {
    let before = object(&old["signals"])?;
    let after = object(&new["signals"])?;
    require(before.keys().all(|k| after.contains_key(k)))?;
    let mut reach = BTreeMap::new();
    for (key, inbox) in after {
        let prior = before.get(key).map(rows).transpose()?.unwrap_or_default();
        let appended = rows(inbox)?.strip_prefix(prior).ok_or(INVALID)?;
        if appended.is_empty() {
            require(before.contains_key(key))?;
            continue;
        }
        // Historical rows keep their original receiver and need not be
        // reachable from the receiver's current location or generation.
        let who = key
            .strip_prefix("@subjective/")
            .and_then(|s| s.split_once('/'))
            .ok_or(INVALID)?
            .0;
        let subject = format!("character:{who}");
        let gen = &next["generations"][&subject];
        let p = person(next, who, gen)?;
        require(*key == format!("@subjective/{who}/{gen}/") && capable(p, "cognition.Memory")?)?;
        for row in appended {
            let spec = &new["spec"]["signals"][text(&row["type"])?];
            let source = text(&row["source"])?;
            let levels = rows(&spec["levels"])?;
            if levels.is_empty() {
                fields(row, &["type", "minute", "source"])?;
            } else {
                fields(row, &["type", "minute", "source", "amplitude"])?;
                require(levels.contains(&row["amplitude"]))?;
            }
            require(row["minute"] == end)?;
            let channel = text(&spec["channel"])?;
            if channel == "self" {
                require(who == source && effects.participants.contains(who))?;
                continue;
            }
            require(
                effects.sources.contains(source)
                    && next["scenes"][source].is_object()
                    && capable(p, "perception.Local")?,
            )?;
            let room = scene(next, p)?;
            let senses = &next["components"][&subject]["play.SensoryDeprivation"];
            let level = senses.get(channel).map(text).transpose()?.unwrap_or("open");
            match channel {
                "sight" | "smell" => require(room == source && level == "open")?,
                "sound" => {
                    let gain = match level {
                        "open" => 1.0,
                        "reduced" => 0.5,
                        _ => return Err(INVALID),
                    };
                    if !reach.contains_key(source) {
                        reach.insert(source, sound(next, source)?);
                    }
                    let power = reach[source].get(room).ok_or(INVALID)?;
                    let threshold = if row["amplitude"] == "low" { 0.6 } else { 0.25 };
                    require(power * gain >= threshold)?;
                }
                _ => return Err(INVALID),
            }
        }
    }
    Ok(())
}

pub(crate) fn validate(
    old: &Value,
    new: &Value,
    state: &Value,
    next: &Value,
    change: Change<'_>,
) -> Result<()> {
    let now = number(&state["world"]["elapsed_minutes"])?;
    let end = number(&next["world"]["elapsed_minutes"])?;
    fields(
        new,
        &[
            "spec",
            "config",
            "resources",
            "events",
            "entities",
            "locks",
            "signals",
            "next",
        ],
    )?;
    if old.is_null() {
        let Change::Tick { command, window } = change else {
            return Err(INVALID);
        };
        require(now == end)?;
        discovery(command, window, None, end)?;
        return install(new, state, now);
    }
    // In particular, do not infer a policy for legacy books.
    require(
        old["spec"].is_object() && old["spec"] == new["spec"] && old["config"] == new["config"],
    )?;
    let events = rows(&old["events"])?;
    let consumed = events.iter().take_while(|e| e["at"] == end).count();
    require(
        !events.first().is_some_and(|e| e["at"].as_u64() < Some(end))
            && rows(&new["events"])? == &events[consumed..],
    )?;
    let prior = object(&old["entities"])?;
    let entities = object(&new["entities"])?;
    let selected = match change {
        Change::Tick { command, .. } => command.get("selected").map(text).transpose()?,
        _ => None,
    };
    if let Some(id) = selected {
        require(prior.get(id).is_some_and(|a| a["status"] == "active") && consumed == 0)?;
    }
    require(prior.keys().all(|id| entities.contains_key(id)))?;
    claims(old, state)?;
    claims(new, next)?;
    let mut effects = Effects::default();
    if let Change::Resume(window) = change {
        require(end == now)?;
        // A start cannot grant itself access by changing the world in the
        // same outcome. Check new claims at admission as well as publication.
        claims(new, state)?;
        resume(old, new, state, next, window, &mut effects)?;
    } else {
        require(entities.len() == prior.len() && old["next"] == new["next"])?;
    }
    let mut paused = None;
    for (id, a) in entities {
        let Some(previous) = prior.get(id) else {
            timeline(a, end)?;
            continue;
        };
        if !live(previous) || selected.is_some_and(|key| key != id) {
            require(previous == a)?;
            continue;
        }
        if matches!(change, Change::Resume(_) | Change::Adjust(_)) && previous == a {
            continue;
        }
        timeline(previous, now)?;
        timeline(a, end)?;
        require(
            ["actor", "gen", "kind", "started_at"]
                .iter()
                .all(|&k| previous[k] == a[k])
                && previous["plan"]["locks"] == a["plan"]["locks"]
                && previous["plan"]["deadline"] == a["plan"]["deadline"],
        )?;
        let who = text(&a["actor"])?;
        person(next, who, &a["gen"])?;
        if !matches!(change, Change::Adjust(actor) if actor == who) {
            require(previous["plan"]["amplitude"] == a["plan"]["amplitude"])?;
        }
        match change {
            Change::Tick { .. } => {
                effects.executed |= tick(previous, a, end, consumed > 0)?;
                if a["status"] == "paused" {
                    require(paused.replace(a).is_none())?;
                }
                if a["status"] != "active" || history(a)? != history(previous)? {
                    effects.participant(state, next, who);
                }
            }
            Change::Adjust(actor) if actor == who => {
                adjustment(previous, a)?;
                effects.participant(state, next, who);
            }
            Change::Adjust(_) => require(previous == a)?,
            Change::Resume(_) => (),
        }
    }
    match change {
        Change::Tick { command, window } => {
            require(end > now)?;
            discovery(command, window, paused, end)?;
            for event in &events[..consumed] {
                if let Some(actor) = event["actor"].as_str() {
                    effects.source(state, actor);
                    effects.source(next, actor);
                }
            }
        }
        Change::Adjust(actor) => require(end == now && effects.participants.contains(actor))?,
        Change::Resume(_) => (),
    }
    resources(&old["resources"], &new["resources"], effects.executed)?;
    signals(old, new, next, end, &effects)
}

#[cfg(test)]
mod tests {
    use super::*;

    const ID: &str = "@activity/work_1";
    const INBOX: &str = "@subjective/b/2/";

    fn state(at: u64) -> Value {
        json!({
            "world":{"elapsed_minutes":at}, "generations":{"character:a":1,"character:b":2},
            "characters":{
                "a":{"spatial":{"scene":"x"},"capabilities":["test.Tool","perception.Local","cognition.Memory"]},
                "b":{"spatial":{"scene":"y"},"capabilities":["perception.Local","cognition.Memory"]}
            },
            "scenes":{"x":{},"y":{}}, "passages":{"p":{"a":"x","b":"y","door":"closed"}},
            "items":{"part":{"location":{"scene":"x"}}}
        })
    }

    fn book() -> Value {
        json!({"spec":{"id":"test/1","claims":{"work":[
            {"key":"character:$actor/tool","mode":"exclusive","capability":"test.Tool"},
            {"key":"scene:x/table","mode":"shared"}, {"key":"item:part","mode":"exclusive"}
        ]},"signals":{"tone":{"channel":"sound","levels":["low","high"]},
            "notice":{"channel":"self","levels":[]}}},
            "config":{},"resources":{"units":2},"events":[],"entities":{},"next":1,"locks":{},"signals":{}})
    }

    fn active() -> Value {
        let mut b = book();
        b["entities"][ID] = json!({"actor":"a","gen":1,"kind":"work","started_at":0,
            "committed_until":0,"status":"active","completed_checkpoints":[],"plan":{
                "amplitude":"low","deadline":8,"locks":["character:a/tool","scene:x/table","item:part"],
                "checkpoints":[{"stage":"one","at":2},{"stage":"two","at":5}]}});
        b["next"] = json!(2);
        b["locks"] = json!({"character:a/tool":ID,"scene:x/table":[ID],"item:part":ID});
        b
    }

    fn advance(old: &Value, new: &Value, end: u64) -> Result<()> {
        validate(
            old,
            new,
            &state(0),
            &state(end),
            Change::Tick {
                command: &json!({"activity":new,"at":end}),
                window: &Value::Null,
            },
        )
    }

    #[test]
    fn install_and_start_are_distinct_and_bound_to_the_applicant() {
        advance(&Value::Null, &book(), 0).unwrap();
        assert!(advance(&Value::Null, &active(), 0).is_err());
        let window = json!({"at":0,"status":"resolved","tasks":[{"scope":"a","gen":1,"blocking_mode":"must_complete"}],
            "answers":{"a":[{"operation":"activity.Start","arguments":{"kind":"work","time_budget":8}}]}});
        let start =
            |b: &Value, s: &Value| validate(&book(), b, s, &state(0), Change::Resume(&window));
        start(&active(), &state(0)).unwrap();
        let mut s = state(0);
        s["items"]["part"]["location"]["scene"] = json!("y");
        assert!(start(&active(), &s).is_err());
        let mut b = active();
        b["locks"]["scene:x/table"] = json!([ID, ID]);
        assert!(start(&b, &state(0)).is_err());
        let mut b = active();
        b["entities"][ID]["plan"]["locks"][0] = json!("character:b/tool");
        b["locks"]["character:b/tool"] = json!(ID);
        b["locks"]
            .as_object_mut()
            .unwrap()
            .remove("character:a/tool");
        assert!(start(&b, &state(0)).is_err());
    }

    #[test]
    fn only_due_execution_can_spend_or_fail() {
        let mut b = active();
        b["entities"][ID]["committed_until"] = json!(1);
        advance(&active(), &b, 1).unwrap();
        b["resources"]["units"] = json!(1);
        assert!(advance(&active(), &b, 1).is_err());
        let a = &mut b["entities"][ID];
        a["status"] = json!("failed");
        a["plan"]["checkpoints"] = json!([]);
        a["completed_checkpoints"] = json!([{"stage":"one","at":1}]);
        b["locks"] = json!({});
        assert!(advance(&active(), &b, 1).is_err());
        b["entities"][ID]["completed_checkpoints"][0]["at"] = json!(2);
        b["entities"][ID]["committed_until"] = json!(2);
        advance(&active(), &b, 2).unwrap();
        b["resources"]["units"] = json!(3);
        assert!(advance(&active(), &b, 2).is_err());
    }

    #[test]
    fn adjustment_checks_reach_generation_and_exact_rows() {
        let adjust = |b: &Value, s: &Value| validate(&active(), b, s, s, Change::Adjust("a"));
        let mut b = active();
        b["entities"][ID]["plan"]["amplitude"] = json!("high");
        b["signals"][INBOX] = json!([{"type":"tone","source":"x","minute":0,"amplitude":"high"}]);
        adjust(&b, &state(0)).unwrap();
        let mut s = state(0);
        s["components"]["character:b"]["play.SensoryDeprivation"]["sound"] = json!("reduced");
        assert!(adjust(&b, &s).is_err());
        let mut forged = b.clone();
        forged["entities"][ID]["plan"]["checkpoints"][0]["stage"] = json!("inserted");
        assert!(adjust(&forged, &state(0)).is_err());
        for row in [
            json!({"type":"tone","source":"x","minute":0,"amplitude":"low"}),
            json!({"type":"tone","source":"x","minute":0,"amplitude":"high","detail":"private"}),
            json!({"type":"notice","source":"b","minute":0}),
        ] {
            let mut forged = b.clone();
            forged["signals"][INBOX][0] = row;
            assert!(adjust(&forged, &state(0)).is_err());
        }
        b["signals"]["@subjective/b/1/"] = b["signals"][INBOX].clone();
        assert!(adjust(&b, &state(0)).is_err());
    }
}
