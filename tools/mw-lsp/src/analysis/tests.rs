use super::*;
const BATTLE: &str = include_str!("../../../../tests/sdk/fixtures/battle.mw");
const INVENTORY: &str = include_str!("../../../../packs/rpg/inventory/blueprint.mw");
const CLOTHING: &str = include_str!("../../../../packs/rpg/clothing/blueprint.mw");
const CURRENT: &str = "file:///current.mw";
const DEP: &str = "file:///inventory.mw";

fn marked(method: &str, input: &str, deps: &[(&str, &str)]) -> Value {
    let offset = input.find('|').unwrap();
    let source = input.replacen('|', "", 1);
    let mut files = vec![(CURRENT, source.as_str())];
    files.extend_from_slice(deps);
    request(&format!("textDocument/{method}"), &source, offset, &files)
}
fn labels(input: &str) -> Vec<String> {
    marked("completion", input, &[(DEP, INVENTORY)])
        .as_array()
        .unwrap()
        .iter()
        .map(|i| i["label"].as_str().unwrap().to_owned())
        .collect()
}
fn location(uri: &str, source: &str, needle: &str, len: usize) -> Value {
    let start = source.find(needle).unwrap();
    json!({"uri":uri,"range":range(source,start,start+len)})
}

#[test]
fn cross_pack_real_sources_and_unsaved_signature() {
    let visible = [(DEP, INVENTORY)];
    let wear = CLOTHING.replacen("Placement.worn", "Placement.wo|rn", 1);
    assert_eq!(
        marked("definition", &wear, &visible),
        location(DEP, INVENTORY, "worn: bool", 4)
    );
    let hover = marked("hover", &wear, &visible);
    let text = hover["contents"]["value"].as_str().unwrap();
    assert!(text.contains("worn: bool") && text.contains("std.inventory @1"));
    let example="pack std.clothing @1 use std.inventory @1 action Wear(actor: node, item: node) requires write { guard ";
    assert_eq!(
        labels(&format!("{example}item:std.inventory::Placement.|")),
        ["at", "relation", "worn"]
    );
    assert!(labels(&format!("{example}item:Placement.|")).is_empty());
    let named = format!("{example}std.inventory::owns(actor: actor, it|)");
    assert_eq!(labels(&named), ["item:"]);
    let items = marked("completion", &named, &visible);
    assert_eq!(items[0]["textEdit"]["newText"], "item: ");
    assert_eq!(
        items[0]["textEdit"]["range"],
        range(
            &named,
            named.find('|').unwrap() - 2,
            named.find('|').unwrap()
        )
    );
    let modified = INVENTORY.replacen(
        "owns(actor: node, item: node)",
        "owns(actor: node, itemRef: node)",
        1,
    );
    let result = marked("completion", &named, &[(DEP, &modified)]);
    assert_eq!(result[0]["label"], "itemRef:");
    let label = format!("{example}std.inventory::owns(ac|tor: actor)");
    let expected = INVENTORY.find("owns(actor:").unwrap() + 5;
    assert_eq!(
        marked("definition", &label, &visible)["range"],
        range(INVENTORY, expected, expected + 5)
    );
    assert!(marked(
        "definition",
        &wear,
        &[(DEP, INVENTORY), ("other.mw", INVENTORY)]
    )
    .is_null());
}

#[test]
fn battle_members_distinguish_owner_and_access_role() {
    for owner in ["Warrior", "Mage"] {
        let call = BATTLE.replacen(
            &format!(":{owner}.Attack("),
            &format!(":{owner}.Att|ack("),
            1,
        );
        let start = BATTLE
            .find(&format!("action Attack(target: node) on {owner}"))
            .unwrap()
            + 7;
        assert_eq!(
            marked("definition", &call, &[])["range"],
            range(BATTLE, start, start + 6)
        );
        let help = marked("signatureHelp", &call.replace("Att|ack(", "Attack(|"), &[]);
        assert!(help["signatures"][0]["label"]
            .as_str()
            .unwrap()
            .contains(owner));
        assert_eq!(
            help["signatures"][0]["parameters"][0]["label"],
            "target: node"
        );
    }
    let prefix = format!("{BATTLE}\naction Extra(attacker: node) requires write {{ ");
    assert_eq!(
        labels(&format!("{prefix}call attacker:Warrior.|")),
        ["Attack"]
    );
    assert_eq!(labels(&format!("{prefix}set attacker:Health.|")), ["hp"]);
    assert_eq!(
        labels(&format!(
            "{prefix}set attacker:Health.hp = attacker:Health.|"
        )),
        ["hp", "alive"]
    );
    assert_eq!(
        labels(&format!("{prefix}guard attacker:Warrior.|")),
        ["strength", "canAttack"]
    );
    assert_eq!(
        labels(&format!("{prefix}emit Damaged {{ source: attacker, |")),
        ["target", "amount"]
    );
    assert_eq!(
        labels(&format!("{prefix}patch attacker:Health {{ |")),
        ["hp"]
    );
    let outline = request("textDocument/documentSymbol", BATTLE, 0, &[]);
    assert!(!outline.to_string().contains("__mw_"));
    let attacks: Vec<_> = outline
        .as_array()
        .unwrap()
        .iter()
        .filter(|s| s["name"] == "Attack")
        .collect();
    assert_eq!(attacks.len(), 2);
    assert_ne!(attacks[0]["selectionRange"], attacks[1]["selectionRange"]);
    assert!(
        attacks[0]["range"]["end"]["line"].as_u64()
            > attacks[0]["selectionRange"]["end"]["line"].as_u64()
    );
}

#[test]
fn forward_recovery_labels_and_nested_calls() {
    let src="pack p @1 action Test(x: node) requires write { guard owns(actor: x, |) }\npredicate owns(actor: node, item: node) = actor == item";
    assert_eq!(labels(src), ["item:"]);
    let short = src.replace("actor: x, |", "actor: |");
    assert!(labels(&short).contains(&"x".to_string()));
    let nested = src.replace("actor: x, |", "item: choose(true, x, x), actor: |");
    let help = marked("signatureHelp", &nested, &[]);
    assert_eq!(help["activeParameter"], 0);
    assert_eq!(
        help["signatures"][0]["label"],
        "predicate owns(actor: node, item: node)"
    );
    let reverse = src.replace("actor: x, |", "item: x, |");
    assert_eq!(labels(&reverse), ["actor:"]);
    assert_eq!(marked("signatureHelp", &reverse, &[])["activeParameter"], 0);
    let incomplete = src.replace("actor: x, |) }", "actor: x, |");
    assert_eq!(labels(&incomplete), ["item:"]);
}

#[test]
fn scopes_filters_loops_and_reactions() {
    let head="pack p @1 component C on node { x: int } event E(actor: node, b: int) action A(x: node) on C requires write { ";
    let graph = format!("{head}for node in x -> Friend ");
    let via = labels(&format!("{graph}via |"));
    assert!(
        via.contains(&"edge".into()) && !via.contains(&"x".into()) && !via.contains(&"node".into())
    );
    let filter = labels(&format!("{graph}via true where |"));
    assert!(
        filter.contains(&"node".into())
            && !filter.contains(&"x".into())
            && !filter.contains(&"self".into())
    );
    let body = format!("{graph}scan 3 limit 3 {{ check ");
    let inside = labels(&format!("{body}|"));
    for name in ["node", "self", "x"] {
        assert!(inside.iter().any(|s| s == name));
    }
    let after = labels(&format!("{body}true }} check |"));
    assert!(!after
        .iter()
        .any(|s| matches!(s.as_str(), "node" | "edge" | "event")));
    let step = format!("{head}step x:C.x to 1 using due limit 3 {{ check ");
    assert!(labels(&format!("{step}|")).contains(&"checkpoint".into()));
    assert!(!labels(&format!("{step}true }} check |")).contains(&"checkpoint".into()));
    let reaction = format!("{head}}} on E when event.|");
    assert_eq!(labels(&reaction), ["actor", "b"]);
    let second = format!("{head}}} on E {{ check |");
    assert!(!labels(&second)
        .iter()
        .any(|s| matches!(s.as_str(), "x" | "self" | "node")));
    let event = format!("{head}}} on E {{ check event.ac|tor == event.actor }}");
    assert_eq!(
        marked("definition", &event, &[]),
        location(CURRENT, &event, "actor: node", 5)
    );
    let query = "pack p @1 query Q(x: node) { scan by_time prefix (x) limit 10 project where |";
    assert!(labels(query).contains(&"node".into()));
    assert!(
        !labels(&query.replace("scan by_time prefix (x) limit 10 ", "")).contains(&"node".into())
    );
}

#[test]
fn malformed_dependency_does_not_publish_incomplete_or_private_members() {
    let dep="pack lib @1 component Bad on node { partial: str, \ncomponent Real on node { value: int }\nproperty extra on Real -> int { return 1 }";
    let input = "pack here @1 use lib @1 predicate p(n: node) = n:lib::|";
    let result = marked("completion", input, &[(DEP, dep)]);
    assert_eq!(result.as_array().unwrap().len(), 1);
    assert_eq!(result[0]["label"], "Real");
    let result = marked(
        "completion",
        &input.replace("::|", "::Real.|"),
        &[(DEP, dep)],
    );
    assert_eq!(result.as_array().unwrap().len(), 1);
    assert_eq!(result[0]["label"], "value");
}

#[test]
fn independent_namespaces_and_scoped_definitions() {
    let head = "pack p @1\r\n// 角色🙂\r\ncomponent Same on node { value: int min 0 = 1 }\n\
              event Same(value: node)\nproperty value on Same -> int { return 2 }\n\
              predicate Same(value: node) = value has Same\n";
    for (expr, needle, len) in [
        ("on S|ame {}", "Same(value: node)\nproperty", 4),
        (
            "on Same { check event.va|lue has Same }",
            "value: node)\nproperty",
            5,
        ),
        ("on Same { check event.value has S|ame }", "Same on node", 4),
        (
            "on Same { check S|ame(value: event.value) }",
            "Same(value: node) =",
            4,
        ),
        (
            "on Same { check Same(va|lue: event.value) }",
            "value: node) =",
            5,
        ),
    ] {
        assert_eq!(
            marked("definition", &format!("{head}{expr}"), &[]),
            location(CURRENT, head, needle, len)
        );
    }
    // A field and computed property sharing an owner are ambiguous, even
    // though the declarations belong to different parser sections.
    let clash = format!("{head}on Same {{ check event.value:Same.v|alue > 0 }}");
    assert!(marked("definition", &clash, &[]).is_null());
    let body=format!("{head}action F(input: node) requires write {{ for node in input -> Link scan 2 limit 2 {{ check ");
    for (expr, needle, len) in [("no|de", "node in input", 4), ("in|put", "input: node", 5)] {
        assert_eq!(
            marked("definition", &format!("{body}{expr}"), &[]),
            location(CURRENT, &body, needle, len)
        );
    }
    assert!(marked("definition", &format!("{body}true }} check no|de"), &[]).is_null());
    let outline = request("textDocument/documentSymbol", head, 0, &[]);
    let start = head.find("value: int min").unwrap();
    assert_eq!(
        outline[1]["children"][0]["range"],
        range(head, start, start + "value: int min 0 = 1".len())
    );
}

#[test]
fn cross_package_event_and_qualified_completions() {
    let deps = [(DEP, INVENTORY)];
    let header = "pack p @1 use std.inventory @1 ";
    let reaction = format!("{header}on std.inventory::Relocated {{ ");
    assert_eq!(
        labels(&format!("{reaction}check event.|")),
        ["actor", "item", "destination", "relation"]
    );
    let code = format!("{reaction}emit std.inventory::Relocated {{ actor: event.actor, |");
    assert_eq!(labels(&code), ["item", "destination", "relation"]);
    let test = format!("{header}predicate a(item: node) = item:");
    assert!(labels(&format!("{test}|")).contains(&"std.inventory::Placement".into()));
    assert!(labels(&format!("{test}std.inve|")).contains(&"inventory::Placement".into()));
    assert_eq!(
        labels(&format!("{test}std.inventory::Plac|")),
        ["Placement"]
    );
    let package = location(DEP, INVENTORY, "std.inventory @1", 13);
    for code in [
        "pack p @1 use std.inv|entory @1",
        &format!("{test}std.inve|ntory::Placement.worn"),
    ] {
        assert_eq!(marked("definition", code, &deps), package);
    }
    let incomplete = format!("{header}predicate test(x: node) = std.inventory::owns(actor: x, |");
    assert_eq!(
        marked("signatureHelp", &incomplete, &deps)["activeParameter"],
        1
    );
}

#[test]
fn source_facts_keep_prefix_and_original_diagnostic() {
    let src="pack p @1\nevent E(z: node, a: node)\n// 🙂\non E { check event.z == 'invalid\ncomponent Ghost on node {}";
    let facts = mw::analyze_source(src);
    let lex_error = mw::lex(src).unwrap_err();
    assert_eq!(facts.diagnostics[0].span, lex_error.span);
    assert_eq!(facts.diagnostics[0].message, lex_error.message);
    assert_eq!(
        facts.tokens.last().unwrap().span.start,
        lex_error.span.start
    );
    assert_eq!(
        facts.items.iter().map(|i| i.complete).collect::<Vec<_>>(),
        [true, true, false]
    );
    assert_eq!(facts.comments.len(), 1);
    let outline = request("textDocument/documentSymbol", src, 0, &[]);
    assert_eq!(outline.as_array().unwrap().len(), 2);
    assert_eq!(outline[1]["children"][0]["name"], "z");
    assert!(mw::parse(src).is_err());
}

#[test]
fn yaml_and_json_signatures_without_fake_definitions() {
    let input = "pack p @1 use dep @1 predicate test(n: node) = n:dep::C.|";
    for (uri,src) in [("dep.yaml","pack: {id: dep, version: 1}\ncomponents: {C: {target: node, fields: {thing: {type: 'ref(node)'}}}}"),
        ("dep.json",r#"{"pack":{"id":"dep","version":1},"components":{"C":{"target":"node","fields":{"thing":{"type":"ref(node)"}}}}}"#)] {
        let deps=[(uri,src)];
        let items=marked("completion",input,&deps);
        assert_eq!(items[0]["label"],"thing");
        let name=input.replace(".|",".thi|ng");
        assert!(marked("definition",&name,&deps).is_null());
        assert!(marked("hover",&name,&deps)["contents"]["value"].as_str().unwrap().contains("thing: node"));
    }
}

#[test]
fn no_code_inside_strings_or_comments_and_truncate_each_token() {
    let prefix = "pack p @1 component C on node { value: str } ";
    for bad in [
        "// x:C.|",
        "predicate t() = 'x:C.|",
        "predicate t() = \"x:C.|\"",
        "predicate t() = '\\x\ncomponent X on node {} x:C.|",
    ] {
        assert!(labels(&format!("{prefix}{bad}")).is_empty());
    }
    let tail="action T(n: node) requires write { guard owns(actor: n, item: n) for node in n -> Friend via edge has C where node has C scan 2 limit 2 { set node:C.value = n:C.value } }";
    for t in mw::lex(tail).unwrap() {
        let part = format!("{prefix}{}", &tail[..t.span.start]);
        let outline = request("textDocument/documentSymbol", &part, 0, &[]);
        assert_eq!(outline[1]["name"], "C");
        for method in ["completion", "hover", "definition", "signatureHelp"] {
            marked(method, &format!("{part}|"), &[]);
        }
    }
}
