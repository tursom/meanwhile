use super::*;

const SOURCE: &str = r#"pack demo.collection @1
component Lot on node { qty: int }
component Link on edge indexed {}
fn above(limitValue: int) -> int {
    return sum lot has Lot where lot:Lot.qty > limitValue { lot:Lot.qty + limitValue }
}
view Stats(threshold: int) {
    project {
        found: exists lot has Lot where lot:Lot.qty > threshold,
        all: forall lot has Lot { lot:Lot.qty > threshold },
        count: count lot has Lot where lot:Lot.qty > threshold,
        total: 1 + above(threshold),
        low: min lot has Lot { lot:Lot.qty },
        high: max lot has Lot { lot:Lot.qty },
    }
}
view Short() {
    project { any: exists lot has Lot where lot:Lot.qty == 2 or 1 / 0 > 0 }
}
view StopEarly() {
    project { every: forall lot has Lot { lot:Lot.qty != 2 and 1 / 0 > 0 } }
}
view Total() { project { total: sum lot has Lot { lot:Lot.qty } } }
view Linked(root: node) {
    project {
        outgoing: sum peer in root -> Link where peer has Lot { peer:Lot.qty },
        incoming: count peer in root <- Link,
        both: count peer in root <-> Link,
    }
}
action Update(first: node) requires write {
    set first:Lot.qty = 4
    node later { Lot { qty: 5 } }
    edge one from first to later { Link {} }
    edge two from first to later { Link {} }
    edge reverse from later to first { Link {} }
    check (sum lot has Lot { lot:Lot.qty }) == 12
    check (sum peer in first -> Link { peer:Lot.qty }) == 10
}
"#;

fn model() -> Case {
    Case::from_docs(&[parse_mw(SOURCE)], vec![])
}

fn stats() -> QueryRequest {
    query("demo.collection.Stats", [("threshold", Int(2))])
}

#[test]
fn reductions_observe_empty_filtered_and_transactional_sources() {
    let c = model();
    let empty = List(vec![map([
        ("found", Bool(false)),
        ("all", Bool(true)),
        ("count", Int(0)),
        ("total", Int(1)),
        ("low", Value::Null),
        ("high", Value::Null),
    ])]);
    assert_eq!(c.data(stats()), empty);
    let lot = "demo.collection.Lot";
    c.seed(vec![
        c.put("a", [(lot, map([("qty", Int(2))]))]),
        c.put("b", [(lot, map([("qty", Int(3))]))]),
    ]);
    assert_eq!(
        c.data(stats()),
        List(vec![map([
            ("found", Bool(true)),
            ("all", Bool(false)),
            ("count", Int(1)),
            ("total", Int(6)),
            ("low", Int(2)),
            ("high", Int(3)),
        ])])
    );
    let mut hidden = stats();
    hidden
        .token
        .scope_grants
        .get_mut(&scope())
        .unwrap()
        .hidden_comps
        .insert(c.id(lot));
    assert_eq!(c.data(hidden), empty);
    for (name, key, expected) in [("Short", "any", true), ("StopEarly", "every", false)] {
        let mut req = query(&format!("demo.collection.{name}"), []);
        req.budget.max_scans = 1;
        assert_eq!(c.data(req), List(vec![map([(key, Bool(expected))])]));
    }
    let args = [("first", node("a"))];
    let mut limited = c.batch(
        "limited",
        vec![call("demo.collection.Update", args.clone())],
    );
    limited.batch.budget.max_scans = 1;
    assert_eq!(
        c.rt.apply(&c.store, &c.packs, limited).unwrap_err().code,
        ErrorCode::BudgetExceeded
    );
    assert_eq!(
        c.data(query("demo.collection.Total", [])),
        List(vec![map([("total", Int(5))])])
    );
    c.apply(c.batch("update", vec![call("demo.collection.Update", args)]));
    let c = reopen(c);
    assert_eq!(
        c.data(query("demo.collection.Total", [])),
        List(vec![map([("total", Int(12))])])
    );
    assert_eq!(
        c.data(query("demo.collection.Linked", [("root", node("a"))])),
        List(vec![map([
            ("outgoing", Int(10)),
            ("incoming", Int(1)),
            ("both", Int(3))
        ])])
    );
}

#[test]
fn typed_zero_and_overflow() {
    let c = Case::from_docs(
        &[parse_mw(
            r#"pack demo.numeric @1
        component Item on node { qty: int }
        view Zero() { project {
            decimalZero: (sum item has Item { decimal("0.5") }) == decimal("0"),
            rationalZero: (sum item has Item { rational("1/2") }) == rational("0"),
            floatZero: (sum item has Item { 0.5 }) == 0.0,
        } }
        view Total() { project { total: sum item has Item { item:Item.qty } } }
    "#,
        )],
        vec![],
    );
    assert_eq!(
        c.data(query("demo.numeric.Zero", [])),
        List(vec![map([
            ("decimalZero", Bool(true)),
            ("rationalZero", Bool(true)),
            ("floatZero", Bool(true)),
        ])])
    );
    let item = "demo.numeric.Item";
    c.seed(vec![
        c.put("a", [(item, map([("qty", Int(i64::MAX))]))]),
        c.put("b", [(item, map([("qty", Int(1))]))]),
    ]);
    let err =
        c.rt.query(&c.store, &c.packs, query("demo.numeric.Total", []))
            .unwrap_err();
    assert!(err.message.contains("overflow"), "{err:?}");
}
