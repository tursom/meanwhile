use meanwhile_vm::{Plan, PlanCache};
use serde_json::{json, Value};

#[test]
fn v8_is_eager_but_branch_mode_skips_untaken_work() {
    for (op, first) in [("and", false), ("or", true)] {
        let expr = json!({"op":op,"args":[first,{"field":"missing"}]});
        let eager = Plan::compile(&expr).unwrap();
        assert!(eager
            .run(&json!({}))
            .unwrap_err()
            .contains("missing local value"));
        let lazy = Plan::compile_short_circuit(&expr).unwrap();
        assert_eq!(lazy.run(&json!({})).unwrap(), first);
        let active = json!({"op":op,"args":[!first,{"field":"x"}]});
        assert!(Plan::compile_short_circuit(&active)
            .unwrap()
            .run(&json!({"x":1}))
            .is_err());
    }
    let fail = json!({"op":"div","args":[1,0]});
    let nested = json!({"op":"choose","args":[{"field":"a"},
        {"op":"choose","args":[{"field":"b"},fail,5]},7]});
    let plan = Plan::compile_short_circuit(&nested).unwrap();
    assert_eq!(plan.run(&json!({"a":false})).unwrap(), 7);
    assert_eq!(plan.run(&json!({"a":true,"b":false})).unwrap(), 5);
    assert!(plan
        .run(&json!({"a":true,"b":true}))
        .unwrap_err()
        .contains("positive divisor"));
    assert!(plan.run(&json!({"a":1})).is_err());
    for bad in [
        json!(true),
        json!({"op":"unknown","args":[]}),
        json!({"op":"not","args":[0]}),
    ] {
        assert!(Plan::compile_short_circuit(&json!({"op":"choose","args":[true,5,bad]})).is_err());
    }
}

#[test]
fn choose_checks_the_selected_local_against_the_inferred_type() {
    let expr = json!({"op":"choose","args":[{"field":"b"},{"field":"x"},1]});
    let plan = Plan::compile_short_circuit(&expr).unwrap();
    assert!(plan.run(&json!({"b":true,"x":false})).is_err());
    assert_eq!(plan.run(&json!({"b":true,"x":2})).unwrap(), 2);
    assert_eq!(plan.run(&json!({"b":false})).unwrap(), 1);
}

#[test]
fn instruction_allowance_is_shared_and_charged_in_execution_order() {
    let add = Plan::compile(&json!({"op":"add","args":[{"field":"x"},2]})).unwrap();
    assert_eq!(add.instruction_count(), 3);
    let mut budget = 6;
    assert!(add.run_with_budget(&json!({}), &mut budget).is_err());
    assert_eq!(budget, 5);
    assert_eq!(
        add.run_with_budget(&json!({"x":1}), &mut budget).unwrap(),
        3
    );
    assert_eq!(budget, 2);
    assert!(add
        .run_with_budget(&json!({"x":2}), &mut budget)
        .unwrap_err()
        .starts_with("E_BUDGET_EXCEEDED"));
    assert_eq!(budget, 0);
    assert_eq!(add.run(&json!({"x":2})).unwrap(), 4);
    let branch = Plan::compile_short_circuit(
        &json!({"op":"choose","args":[false,{"op":"div","args":[1,0]},4]}),
    )
    .unwrap();
    let mut budget = 4; // test, branch, false arm, select
    assert_eq!(branch.run_with_budget(&json!({}), &mut budget).unwrap(), 4);
    assert_eq!(budget, 0);
}

#[test]
fn input_code_frame_and_number_bounds() {
    let exceeded = |err: String| assert!(err.starts_with("E_BUDGET_EXCEEDED"), "{err}");
    let mut deep = Value::Bool(true);
    for _ in 0..19 {
        deep = json!({"op":"not","args":[deep]});
    }
    assert_eq!(
        Plan::compile(&deep).unwrap().run(&json!({})).unwrap(),
        false
    );
    exceeded(Plan::compile(&json!({"op":"not","args":[deep]})).unwrap_err());
    let mut wide = json!(1);
    for _ in 0..9 {
        wide = json!({"op":"add","args":[wide,wide]});
    }
    let full = json!({"op":"floor","args":[wide]});
    let plan = Plan::compile(&full).unwrap();
    assert_eq!(plan.instruction_count(), 1024);
    assert_eq!(plan.run(&json!({})).unwrap(), 512);
    exceeded(Plan::compile(&json!({"op":"floor","args":[full]})).unwrap_err());

    let read = Plan::compile(&json!({"field":"x"})).unwrap();
    for d in ["1".repeat(1235), "9".repeat(1234)] {
        exceeded(
            read.run(&json!({"x":{"numerator":1,"denominator":d}}))
                .unwrap_err(),
        );
    }
    let tiny = json!({"numerator":1,"denominator":"9".repeat(700)});
    let square = Plan::compile(&json!({"op":"mul","args":[{"field":"x"},{"field":"x"}]})).unwrap();
    exceeded(square.run(&json!({"x":tiny})).unwrap_err());
}

#[test]
fn cloned_plans_survive_cache_eviction_and_isolate_frames() {
    let mut cache = PlanCache::default();
    let mut expr = json!({"op":"add","args":[{"field":"x"},1]});
    let plan = cache.compile(&expr).unwrap();
    expr["args"][1] = json!(100);
    assert_eq!(
        cache.compile(&expr).unwrap().run(&json!({"x":1})).unwrap(),
        101
    );
    for i in 0..32 {
        cache.compile(&json!(i)).unwrap();
    }
    std::thread::scope(|threads| {
        for x in 0..8 {
            let p = &plan;
            threads.spawn(move || {
                assert!(p.run(&json!({})).is_err());
                assert_eq!(p.run(&json!({"x":x})).unwrap(), x + 1);
            });
        }
    });
}
