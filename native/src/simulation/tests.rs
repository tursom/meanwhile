use super::*;

fn plan(minutes: u64) -> Value {
    json!({"start":0,"turn":{"minutes":minutes,"input":"wait","narration":"later"},
        "node":17,"controlled_id":"player","simulation":{},"private":{}})
}

fn task(id: &str, due: u64) -> Value {
    json!({"task_id":id,"due_time":due,"event":{"event_id":id,"event_type":"note"}})
}

#[test]
fn followup_drains_same_minute_before_decision_and_discards_endpoint() {
    let mut setup = plan(0);
    let mut call = task("call", 4);
    call["requires_player_decision"] = json!(true);
    call["reason"] = json!("call");
    let mut first = task("first", 1);
    first["followups"] = json!([call]);
    setup["simulation"]["schedule"] = json!([first, task("also", 4), task("later", 5)]);
    let private = run(&setup).unwrap()["edits"].take();
    assert_eq!(private.as_object().unwrap().len(), 6);
    let mut request = plan(20);
    request["private"] = private;
    request["turn"]["actions"] = json!([{"id":"ignored"}]);
    request["simulation"]["events"] = json!([{"invalid":"ignored"}]);
    let result = run(&request).unwrap();
    assert_eq!(
        result["report"]["executed"],
        json!(["first", "also", "call"])
    );
    assert_eq!(
        result["draft"],
        json!({"input":"wait","narration":"call","minutes":4})
    );
    assert_eq!(result["edits"]["causal/events/call"]["recorded_at"], 17);
    assert_eq!(result["edits"].get("scheduled/call"), Some(&Value::Null));
    assert!(result["edits"].get("scheduled/later").is_none());
    assert_eq!(run(&request).unwrap(), result);
}

#[test]
fn clock_bounds_and_native_priority() {
    let mut request = plan(4);
    request["start"] = json!(LIMIT - 4);
    assert!(run(&request).is_err());
    request["start"] = json!(0);
    let mut call = task("call", 2);
    call["requires_player_decision"] = json!(true);
    request["private"] =
        json!({"@schedule/000000000000000002/call":"scheduled/call","scheduled/call":call});
    request["forecast"] = json!({"interrupted":true,"actual_until":2,"reason":"domain"});
    let result = run(&request).unwrap();
    assert_eq!(result["report"]["reason"], "domain");
    assert_eq!(result["report"]["executed"], json!(["call"]));
    request["turn"] = json!({"advance":{"event_only":true}});
    let pulse = run(&request).unwrap();
    assert_eq!(pulse["report"]["target_time"], 0);
    assert_eq!(pulse["edits"], json!({}));
}

#[test]
fn body_is_type_sensitive_but_node_is_not_identity() {
    let mut input = plan(0);
    let event = json!({"event_type":"note","event_id":"fact","facts":{"v":1}});
    input["simulation"]["events"] = json!([event]);
    input["private"] = run(&input).unwrap()["edits"].take();
    input["node"] = json!(41);
    assert_eq!(run(&input).unwrap()["edits"], json!({}));
    for changed in [json!(true), json!(1.0)] {
        input["simulation"]["events"][0]["facts"]["v"] = changed;
        assert!(run(&input).unwrap_err().contains("Conflicting event_id"));
    }
    input["node"] = json!(16);
    input["simulation"]["events"] =
        json!([{"event_type":"note","event_id":"child","causal_parents":["fact"]}]);
    assert!(run(&input).unwrap_err().contains("Parent in the future"));
}

#[test]
fn macro_window_charges_peak_day_and_rolls_back_bad_proposal() {
    let mut input = plan(20_000);
    input["private"] = json!({"@evaluate/000000000000002000/cue":"cue", "director/cue":{
        "candidate_id":"cue","subgraph_root_id":"node:x","next_eval_minute":2000,
        "total_score":0.9,"cooldown_until":0,"beat":{"events":[{"event_id":"x"},
        {"event_id":"y","actor_ids":["character:player"]}]}}});
    let result = run(&input).unwrap();
    let edits = &result["edits"];
    assert_eq!(result["report"]["director"]["discarded"], json!(["cue"]));
    assert_eq!(edits["director_budget/1"], 1);
    assert_eq!(edits["director/cue"]["cooldown_until"], 21440);
    assert!(edits.get("causal/events/x").is_none());
}
