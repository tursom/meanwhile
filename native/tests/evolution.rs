use meanwhile_native::evolution::run;
use serde_json::{json, Value};

fn rule(id: &str) -> Value {
    json!({"id":id,"kind":"s.Cell","alias":"x","trigger":"tick","clock":"s.Clock",
        "event":"","watch":null,"transition":"any","guard":true,"locals":{},"outputs":{},
        "changes":[],"emits":[],"thresholds":[]})
}

fn change(op: &str, merge: &str, value: Value) -> Value {
    json!({"key":"n","op":op,"merge":merge,"value":value,"priority":0,
        "minimum":0,"maximum":9007199254740991_i64,"clamp_low":true,"clamp_high":false})
}

fn input(rules: Vec<Value>) -> Value {
    json!({"op":"settle","now":0,"until":1,"reference":false,"clock":"s.Clock",
        "program_pending":[],"program_watches":{},"program_remainders":{},"rules":rules,
        "nodes":{"a":{"type":"s.Cell","properties":{"n":3},"generation":0}},"edges":{}})
}

#[test]
fn projection_uses_vm_and_checks_far_endpoint() {
    let mut r = rule("s.Total");
    r["outputs"] = json!({"s.total":["query","sum","x","outgoing","s.Link",true,null,
        ["scalar",{"op":"mul","args":[{"field":"f0"},{"field":"f1"}]},
        [["read","target","n"],["read","edge","k"]]],null]});
    let mut req = input(vec![r]);
    req["op"] = json!("derive");
    req["order"] = json!(["s.total"]);
    req["edges"] = json!({"e":{"type":"s.Link","source":"a","target":"a","properties":{"k":4}}});
    assert_eq!(run(&req).unwrap(), json!({"a":{"s.total":12}}));
    req["node_types"] = json!({"s.Cell":{"fields":{"n":{"audience":"self"}}}});
    assert!(run(&req).unwrap_err().contains("non-public"));
}

#[test]
fn quiet_prefix_stops_on_delivery_and_finishes_handlers() {
    let mut burn = rule("s.Burn");
    burn["changes"] = json!([change("linear", "exclusive", json!([-1, 3]))]);
    burn["thresholds"] = json!([["n",false,1,{"type":"s.Stop","decision":true,"after":2}]]);
    let mut hear = rule("s.Hear");
    hear["trigger"] = json!("event");
    hear["event"] = json!("s.Stop");
    hear["emits"] = json!([{"type":"s.Done"}]);
    let mut req = input(vec![burn, hear]);
    req["until"] = json!(1_000_000);
    let answer = run(&req).unwrap();
    req["reference"] = json!(true);
    assert_eq!(answer, run(&req).unwrap());
    assert_eq!(answer["now"], 8);
    assert_eq!(answer["result"]["writes"], json!([["a", "n", 1]]));
    assert_eq!(answer["events"][1]["parents"][0], answer["events"][0]["id"]);
    assert_eq!(answer["events"][1]["type"], "s.Done");
}

#[test]
fn priority_conflict_does_not_publish_and_losers_do_not_emit() {
    let mut a = rule("s.A");
    a["changes"] = json!([change("set", "priority", json!(7))]);
    a["emits"] = json!([{"type":"s.Lost"}]);
    let mut b = rule("s.B");
    b["changes"] = json!([change("set", "priority", json!(8))]);
    let mut req = input(vec![a, b]);
    assert!(run(&req).unwrap_err().contains("priority tie"));
    req["rules"][1]["changes"][0]["priority"] = json!(1);
    let result = run(&req).unwrap();
    assert_eq!(result["events"], json!([]));
    assert_eq!(result["result"]["writes"], json!([["a", "n", 8]]));
    assert_eq!(req["nodes"]["a"]["properties"]["n"], 3);
}
