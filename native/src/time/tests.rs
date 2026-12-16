use super::{run, AMOUNT, RANGE};
use serde_json::{json, Value};

#[test]
fn clock_phase_and_week_rollover() {
    let mut input = json!({"op":"tick", "day":9, "weekday":"日", "elapsed_minutes":1439,
                           "clock":null, "minutes":1});
    assert_eq!(
        run(&input).unwrap(),
        json!({"day":10,"weekday":"一","occasion":null,"elapsed_minutes":1440})
    );
    input["clock"] = json!([0, 4]);
    assert_eq!(
        run(&input).unwrap(),
        json!({"day":9,"clock":"00:05","elapsed_minutes":1440})
    );
    input["clock"] = json!([23, 59]);
    input["minutes"] = json!(7 * 1440 + 2);
    assert_eq!(
        run(&input).unwrap(),
        json!({"day":17,"clock":"00:01","weekday":"一","occasion":null,"elapsed_minutes":11521})
    );
    for bad in [json!(true), json!(-1), json!(0.5)] {
        input["minutes"] = bad;
        assert_eq!(run(&input).unwrap_err(), "minutes 应为非负整数");
    }
}

fn payment() -> Value {
    json!({"op":"payment", "roles":{"actor":"character:a","recipient":"character:b"},
           "params":{"amount":3,"reason":"结账"}, "wallets":{"a":{"cash":4},"b":{"cash":0}}})
}

#[test]
fn ordered_wallet_effects_and_external_endpoints() {
    let mut request = payment();
    let debit = json!({"owner":"character:a","field":"cash","before":4,"after":1});
    let credit = json!({"owner":"character:b","field":"cash","before":0,"after":3});
    assert_eq!(
        run(&request).unwrap(),
        json!({"type":"economy.Paid","effects":[debit, credit]})
    );
    request["roles"]["recipient"] = json!("external");
    assert_eq!(run(&request).unwrap()["effects"], json!([debit]));
    request["roles"]["actor"] = json!("external");
    assert_eq!(run(&request).unwrap_err(), "收支双方无效");
    request["roles"]["recipient"] = json!("character:b");
    assert_eq!(run(&request).unwrap()["effects"], json!([credit]));
}

#[test]
fn payment_validation_order_and_bounds() {
    let mut request = payment();
    for amount in [json!(false), json!(0), json!(-1), json!(2.0), json!("3")] {
        request["params"]["amount"] = amount;
        assert_eq!(run(&request).unwrap_err(), AMOUNT);
    }
    request["params"] = json!({"amount":5, "reason":"\u{1f}　"});
    assert_eq!(run(&request).unwrap_err(), AMOUNT);
    request["params"]["reason"] = json!("x");
    request["wallets"]["b"] = json!({});
    assert_eq!(run(&request).unwrap_err(), "收支双方需要 economy.Wallet");
    request["wallets"]["b"]["cash"] = json!(i64::MAX);
    assert_eq!(run(&request).unwrap_err(), "余额不足");
    request["params"]["amount"] = json!(4);
    assert_eq!(run(&request).unwrap_err(), RANGE);
    request["params"]["amount"] = json!("0x10000000000000001");
    request["wallets"]["a"]["cash"] = json!("0x10000000000000000");
    assert_eq!(run(&request).unwrap_err(), "余额不足");
    request["wallets"]["a"]["cash"] = json!("0x10000000000000002");
    assert_eq!(run(&request).unwrap_err(), RANGE);
    request["roles"]["actor"] = json!("external");
    request["params"]["amount"] = json!(u64::MAX);
    assert_eq!(run(&request).unwrap_err(), RANGE);
    request["params"]["extra"] = json!(0);
    assert_eq!(run(&request).unwrap_err(), "支付字段无效");
}

#[test]
fn stable_ties_cancellations_and_deferred_conflicts() {
    let input = json!({"op":"dispatch", "now":7, "edits":[["y",true],["b",true]],
        "scenes":[[8,["scene:a","lighting"],false], [7,["character:p","pose"],false],
                  [7,["scene:b","lighting"],false]],
        "named":{"z":[7,["node:a","f"],false], "a":[7,null,false], "b":[7,null,false],
                 "c":[6,["node:a","f"],false], "d":[7,["node:a","f"],false],
                 "e":[7,["world","f"],true], "y":[3,null,false]},
        "computed":[["scene:b","lighting"]], "effects":[["p","pose"]]});
    assert_eq!(
        run(&input).unwrap(),
        json!({"keep":[0],"cancelled":["b","y"],"order":[
        [6,1,"c",false],[7,0,1,true],[7,0,2,true],[7,1,"a",false],[7,1,"d",false],
        [7,1,"e",true],[7,1,"z",true]]})
    );
}

#[test]
fn cancellation_errors_follow_edit_order_even_at_the_deadline() {
    let mut input = json!({"op":"dispatch", "now":4, "edits":[["z",true],["a",false]],
        "scenes":[], "named":{"a":[4,null,false]}, "computed":[], "effects":[]});
    assert_eq!(run(&input).unwrap_err(), "没有待取消的定时任务：z");
    input["edits"] = json!([["a", false], ["z", true]]);
    assert_eq!(run(&input).unwrap_err(), "定时任务 ID 重复：a");
    input["edits"] = json!([["a", true]]);
    assert_eq!(run(&input).unwrap(), json!({"cancelled":["a"],"order":[]}));
}

#[test]
fn registration_and_validation_use_input_order() {
    let input = json!({"op":"deadlines", "now":12, "after":{"b":7,"a":3}});
    assert_eq!(run(&input).unwrap(), json!({"b":19,"a":15}));
    let mut check = json!({"op":"validate", "now":12, "tasks":[["z",15,["world","f"]],
        ["y",15,null], ["x",15,["world","f"]], ["a",12,null]]});
    assert_eq!(run(&check).unwrap(), json!({"x":"定时任务冲突：x"}));
    check["tasks"][2][1] = json!(16);
    assert_eq!(run(&check).unwrap(), json!({"a":"定时任务已到期：a"}));
}
