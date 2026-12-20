use meanwhile_blueprint::mw::{self, verify, verify::Domain};
use meanwhile_blueprint::package::Header;
use meanwhile_model::Value::{Bool, Int, Str};
use serde_json::json;

const BUSINESS: &str = "pack demo.audit @1
use demo.trade @1
fn moneyConserved() -> bool { return true }
fn bankrupt(player: node) -> bool { return player:demo.trade::Wallet.balance == 0 }
view Status() { project { ok: moneyConserved() } }";

const MODELS: &str = r#"verify TransferModel {
    domain Player = nodes has demo.trade::Wallet
    domain Amount = [-1, 0, 1]
    explore demo.trade::Transfer { sender: Player receiver: Player amount: Amount }
    invariant Conservation: moneyConserved()
    invariant NonNegative(player: Player): player:demo.trade::Wallet.balance >= 0
    cover Empty(player: Player): bankrupt(player)
}
verify Local {
    explore Tick {}
    explore Reset { account: Player }
    cover Empty(p: Player, flag: Flag, label: Label, n: Amount):
        flag and n >= 0 and demo.trade::named(p, label)
    invariant Ready(): true
    domain Player = nodes has Account
    domain Amount = [-9223372036854775808]
    domain Flag = [true, false]
    domain Label = ["a", 'b']
}"#;

#[test]
fn standalone_models_lower_to_private_boolean_filters_only_on_request() {
    let source = format!("{BUSINESS}\n{MODELS}");
    assert!(mw::syntax_diagnostics(&source).is_empty());
    let ordinary = mw::parse(&source).unwrap();
    let original = mw::parse(BUSINESS).unwrap();
    assert_eq!(
        serde_json::to_value(&ordinary).unwrap(),
        serde_json::to_value(&original).unwrap()
    );
    let (plain, none) = verify::parse(BUSINESS).unwrap();
    assert!(none.is_empty());
    assert_eq!(plain.doc, ordinary.doc);

    let (doc, models) = verify::parse(&source).unwrap();
    let [trade, local] = models.as_slice() else {
        panic!("expected two models")
    };
    assert_eq!(trade.name, "TransferModel");
    assert_eq!(
        trade.domains["Player"],
        Domain::Nodes("demo.trade.Wallet".into())
    );
    assert_eq!(
        trade.domains["Amount"],
        Domain::Values(vec![Int(-1), Int(0), Int(1)])
    );
    let action = &trade.actions[0];
    assert_eq!(action.action, "demo.trade.Transfer");
    assert_eq!(
        json!(action.args),
        json!({"sender":"Player", "receiver":"Player", "amount":"Amount"})
    );
    let [total, balance, empty] = trade.properties.as_slice() else {
        panic!("expected three properties")
    };
    assert_eq!(total.name, "Conservation");
    assert!(total.bindings.is_empty());
    assert_eq!(balance.expect, verify::Expectation::Invariant);
    assert_eq!(empty.expect, verify::Expectation::Cover);
    assert_eq!(empty.bindings["player"], "Player");
    for (span, text) in [
        (trade.span, "verify"),
        (action.span, "explore"),
        (balance.span, "invariant"),
        (empty.span, "cover"),
    ] {
        assert_eq!(&source[span.start..span.end], text);
    }
    assert_eq!(local.name, "Local");
    assert_eq!(local.actions[0].action, "Tick");
    assert!(local.actions[0].args.is_empty());
    assert_eq!(local.domains["Player"], Domain::Nodes("Account".into()));
    assert_eq!(local.domains["Amount"], Domain::Values(vec![Int(i64::MIN)]));
    assert_eq!(
        local.domains["Flag"],
        Domain::Values(vec![Bool(true), Bool(false)])
    );
    assert_eq!(
        local.domains["Label"],
        Domain::Values(vec![Str("a".into()), Str("b".into())])
    );

    let views = &doc.doc["views"];
    assert_eq!(views["Status"], original.doc["views"]["Status"]);
    assert_eq!(doc.blueprint().unwrap().views.len(), 6);
    assert_eq!(views[&total.view]["params"], json!({}));
    assert_eq!(
        views[&balance.view]["params"],
        json!({"player":"ref(node)"})
    );
    assert_eq!(
        views[&local.properties[0].view]["params"],
        json!({"p":"ref(node)", "flag":"bool", "label":"str", "n":"int"})
    );
    for (property, predicate) in [
        (total, "moneyConserved()"),
        (balance, "get(player, demo.trade.Wallet.balance) >= 0"),
        (empty, "bankrupt(player)"),
        (
            &local.properties[0],
            "flag and n >= 0 and demo.trade.named(p, label)",
        ),
        (&local.properties[1], "true"),
    ] {
        assert_eq!(
            views[&property.view]["body"],
            json!([{"op":"project", "where":predicate, "fields":{"matched":"true"}}])
        );
        assert_eq!(
            doc.locate(&format!("views.{}", property.view)),
            property.span
        );
    }
    assert_eq!(doc.external_calls.len(), 1);
    assert_eq!(doc.external_calls[0].name, "demo.trade.named");
}

#[test]
fn packages_validate_models_across_members_without_exporting_them() {
    let header = Header {
        name: "demo.audit".into(),
        version: 1,
        name_span: mw::lex("demo").unwrap()[0].span,
        dependencies: vec![],
    };
    let business = ("a.mw", "action Tick() requires write {}");
    let checks = ("b.mw", MODELS);
    assert!(mw::syntax_member(MODELS).is_empty());
    let doc = mw::parse_package(&header, &[business, checks]).unwrap();
    assert_eq!(
        doc.doc,
        mw::parse_package(&header, &[business]).unwrap().doc
    );
    assert!(doc.external_calls.is_empty());
    let error = mw::parse_package(&header, &[checks, ("c.mw", MODELS)]).unwrap_err();
    assert_eq!(error.span.file, 2);
    assert!(error.message.contains("duplicate verify model") && error.message.contains("b.mw"));
}

#[test]
fn reject_invalid_domains_bindings_and_incomplete_models_in_all_modes() {
    let mut invalid = vec![
        "invariant Ok: true",
        "explore Tick {}",
        "explore Tick {} explore Tick {} cover Ok: true",
        "explore Tick {} invariant Ok: true cover Ok: false",
        "domain D = [1] domain D = [2] explore Tick {} cover Ok: true",
        "explore Tick { x: Missing } cover Ok: true",
        "explore Tick {} cover Ok(x: Missing): true",
        "domain D = [1] explore Tick { x: D x: D } cover Ok: true",
        "domain D = [1] explore Tick {} cover Ok(x: D, x: D): true",
        "domain D = [1] explore Tick {} cover Ok(self: D): true",
        "domain D = [1] explore Tick {} cover Ok(x: D y: D): true",
        "explore Tick {} invariant Bad: (true and)",
        "explore Tick {} expect empty Problems",
    ]
    .into_iter()
    .map(String::from)
    .collect::<Vec<_>>();
    for value in [
        "[]",
        "[1, true]",
        "['a', 1]",
        "[null]",
        "[1.0]",
        "[1+2]",
        "[9223372036854775808]",
        "nodes Wallet",
    ] {
        invalid.push(format!(
            "domain D = {value} explore Tick {{}} cover Ok: true"
        ));
    }
    for body in invalid {
        let source = format!("pack demo.audit @1 verify Test {{ {body} }}");
        let err = mw::parse(&source).unwrap_err();
        assert_eq!(verify::parse(&source).unwrap_err().span, err.span, "{body}");
        assert_eq!(mw::syntax_diagnostics(&source)[0].span, err.span, "{body}");
    }
}

#[test]
fn synthetic_names_never_overwrite_a_view_or_query_in_either_order() {
    let model = "verify Test { explore Tick {} invariant Ready: true }";
    let (_, models) = verify::parse(&format!("pack demo @1 {model}")).unwrap();
    let name = &models[0].properties[0].view;
    for kind in ["view", "query"] {
        let user = format!("{kind} {name}() {{ project {{ ok: true }} }}");
        for declarations in [format!("{model} {user}"), format!("{user} {model}")] {
            let source = format!("pack demo @1 {declarations}");
            assert!(mw::parse(&source).unwrap_err().message.contains(name));
            assert!(verify::parse(&source).unwrap_err().message.contains(name));
        }
    }
}
