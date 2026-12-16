use super::{amount, array, integer, Checked, INVALID};
use meanwhile_vm::PlanCache;
use serde_json::{json, Value};
use std::cell::RefCell;

// Only the compiled policy is reusable. Never cache account data or clock values.
thread_local! {
    static PLANS: RefCell<PlanCache> = RefCell::default();
}

fn text(value: &Value) -> Checked<&str> {
    let s = value.as_str().ok_or(INVALID)?;
    // Python str.strip also treats the four ASCII information separators as space.
    if s.chars().count() > 512
        || s.chars()
            .all(|c| c.is_whitespace() || ('\x1c'..='\x1f').contains(&c))
    {
        return Err(INVALID);
    }
    Ok(s)
}

fn encode(input: &Value, op: &str, turn: i64, minute: i64) -> Checked<Value> {
    let who = text(&input["subject"])?;
    let seq = amount(&input["seq"])?;
    let [base, stability] = array(&input["channel"])? else {
        return Err(INVALID);
    };
    let mut row = json!({"subject":who, "seq":seq, "turn":turn, "minute":minute,
                         "base":amount(base)?, "stability":amount(stability)?, "last_strengthened":minute});
    let participated = if op == "observation" {
        row["summary"] = text(&input["summary"])?.into();
        row["source"] = text(&input["source"])?.into();
        row["event"] = format!("acted_{seq}").into();
        row["imported"] = false.into();
        row["epistemic_source"] = "perceived".into();
        true
    } else if op == "speech" {
        let words = input.get("words").ok_or(INVALID)?;
        let precision = input["precision"].as_str().ok_or(INVALID)?;
        let summary = match precision {
            "self" => format!("我说过：“{}”", text(words)?),
            "clear" => format!("听到有人说：“{}”", text(words)?),
            "muffled" if words.is_null() => "听到模糊的人声。".into(),
            _ => return Err(INVALID),
        };
        row["summary"] = Value::String(summary);
        text(&row["summary"])?;
        row["precision"] = precision.into();
        row["event"] = format!("spoken_{seq}").into();
        row["imported"] = false.into();
        row["epistemic_source"] = "perceived".into();
        precision == "self"
    } else {
        let imported = input["imported"].as_bool().ok_or(INVALID)?;
        row["event"] = text(&input["event"])?.into();
        row["summary"] = text(&input["summary"])?.into();
        row["imported"] = imported.into();
        row["epistemic_source"] = (if imported { "imported" } else { "reported" }).into();
        input["participated"].as_bool().ok_or(INVALID)?
    };
    row["role"] = (if participated {
        "core.Participated"
    } else {
        "core.Witnessed"
    })
    .into();
    Ok(row)
}

pub(crate) fn retention(policy: &Value, row: &Value, turn: i64, minute: i64) -> Checked<i64> {
    let anchor = amount(&row["last_strengthened"])?;
    let since = amount(row.get("strengthened_turn").unwrap_or(&row["turn"]))?;
    if turn < since || minute < anchor {
        return Ok(0);
    }
    let stability = amount(&row["stability"])?
        .checked_mul(amount(&policy["minutes_per_unit"])?)
        .ok_or(INVALID)?;
    let plan = PLANS
        .with(|cache| cache.borrow_mut().compile(&policy["ast"]))
        .map_err(|_| INVALID)?;
    let values = json!({"elapsed_minutes":minute, "last_strengthened":anchor,
                        "base":integer(&row["base"])?, "stability":stability});
    integer(&plan.run(&values).map_err(|_| INVALID)?)
}

pub(super) fn run(op: &str, input: &Value) -> Checked<Value> {
    let turn = amount(&input["turn"])?;
    let minute = amount(&input["minute"])?;
    if matches!(op, "encode" | "speech" | "observation") {
        return encode(input, op, turn, minute);
    }
    let row = &input["record"];
    let policy = &input["policy"];
    let value = retention(policy, row, turn, minute)?;
    if op == "retention" {
        return Ok(value.into());
    }
    // Check loss before idempotence: even the same turn may span many days.
    if value < amount(&policy["gist"])? {
        return Ok(Value::Null);
    }
    if op == "project" {
        return Ok(json!({"event":row.get("event").ok_or(INVALID)?,
                         "role":row.get("role").ok_or(INVALID)?,
                         "summary":row.get("summary").ok_or(INVALID)?}));
    }
    let mut updated = row.clone();
    if row["strengthened_turn"].as_i64() != Some(turn) {
        let gain = &policy["reinforcement"];
        updated["base"] = value
            .saturating_add(amount(&gain["bonus"])?)
            .min(100)
            .into();
        updated["stability"] = amount(&row["stability"])?
            .saturating_add(amount(&gain["stability_gain"])?)
            .min(amount(&policy["ceiling"])?)
            .into();
        updated["last_strengthened"] = minute.into();
        updated["strengthened_turn"] = turn.into();
    }
    Ok(updated)
}
