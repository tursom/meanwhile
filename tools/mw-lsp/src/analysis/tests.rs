use super::*;
const BATTLE: &str = include_str!("../../../../tests/sdk/fixtures/battle.mw");
const INVENTORY: &str = include_str!("../../../../packs/rpg/inventory/blueprint.mw");
const CLOTHING: &str = include_str!("../../../../packs/rpg/clothing/blueprint.mw");
const CURRENT: &str = "file:///current.mw";
const DEP: &str = "file:///inventory.mw";

fn request(method: &str, source: &str, offset: usize, inputs: &[(&str, &str)]) -> Value {
    let mut files: Vec<_> = inputs
        .iter()
        .enumerate()
        .map(|(group, &(uri, text))| File {
            uri,
            text,
            group,
            kind: Kind::Standalone,
        })
        .collect();
    if files.is_empty() {
        files.push(File {
            uri: CURRENT,
            text: source,
            group: 0,
            kind: Kind::Standalone,
        });
    }
    super::request(method, offset, &files)
}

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
fn guide_read_references_use_the_declared_namespace_and_dependency() {
    let lib = "pack lib.ui @1\ncomponent Card on node { title: str }\n\
               view Card() { project { title: 'hi' } }\n\
               fn Card() -> bool { return true }\n\
               query Current() { project { n: 1 } }\n\
               guide { focus: { active: bool default true } }";
    let deps = [(DEP, lib)];
    let head = "pack p @1 use lib.ui @1\nview Local() { project { n: 1 } }\nguide { ";
    for (body, needle, name) in [
        ("entry: [lib.ui::Ca|rd]", "Card() {", "Card"),
        (
            "focus: { n: int from lib.ui::Cur|rent }",
            "Current()",
            "Current",
        ),
        (
            "lenses: { one: { views: [lib.ui::Car|d] } }",
            "Card() {",
            "Card",
        ),
        ("components: { lib.ui::Car|d: {} }", "Card on", "Card"),
        (
            "components: { lib.ui::Card: { fields: { ti|tle: '标题' } } }",
            "title: str",
            "title",
        ),
        ("note when lib.ui::Ca|rd(): 'ok'", "Card() ->", "Card"),
        ("note when act|ive: 'ok'", "active: bool", "active"),
    ] {
        assert_eq!(
            marked("definition", &format!("{head}{body} }}"), &deps),
            location(DEP, lib, needle, name.len()),
            "{body}"
        );
    }
    let local = format!("{head}entry: [Loc|al] }}");
    assert_eq!(
        marked("definition", &local, &deps),
        location(CURRENT, head, "Local()", 5)
    );
    assert!(marked("definition", &format!("{head}entry: [Ca|rd] }}"), &deps).is_null());
    let items = marked("completion", &format!("{head}entry: [Local, |] }}"), &deps);
    let names: Vec<_> = items
        .as_array()
        .unwrap()
        .iter()
        .map(|v| &v["textEdit"]["newText"])
        .collect();
    assert_eq!(names, ["Local", "lib.ui::Card", "lib.ui::Current"]);
    let items = marked(
        "completion",
        &format!("{head}focus: {{ n: int from lib.ui::Cu|"),
        &deps,
    );
    assert_eq!(items[0]["textEdit"]["newText"], "Current");
}

#[test]
fn guide_yaml_focus_and_view_have_no_synthetic_location() {
    let yaml = "pack: {id: lib, version: 1}\nguide: {focus: {active: {type: bool}}}\n\
                views: {Overview: {params: {}, body: []}}";
    let deps = [("file:///lib.yaml", yaml)];
    let head = "pack p @1 use lib @1 guide { ";
    for (body, signature) in [
        ("note when act|ive: 'ok'", "active: bool"),
        ("entry: [lib::Over|view]", "view Overview"),
    ] {
        let src = format!("{head}{body} }}");
        assert!(marked("definition", &src, &deps).is_null());
        assert!(marked("hover", &src, &deps)["contents"]["value"]
            .as_str()
            .unwrap()
            .contains(signature));
    }
    let src = format!("{head}focus: {{ active: bool default true }} note when act|ive: 'ok' }}");
    assert_eq!(
        marked("definition", &src, &deps),
        location(CURRENT, &src, "active: bool", 6)
    );
}

#[test]
fn guide_focus_is_not_an_operation_parameter_or_a_body_local() {
    let head = "pack p @1\nguide { focus: { who: node, guide: bool } }\n\
                component C on node { ok: bool }\n\
                fn ready() on C -> bool { return self:C.ok }\n";
    let action = format!("{head}action Do(who: node, other: int) requires write {{ guide {{ ");
    for (tail, needle, name) in [
        ("when: wh|o:C.ready()", "who: node, guide", "who"),
        ("when: who:C.re|ady()", "ready() on", "ready"),
        ("when: gu|ide", "guide: bool", "guide"),
        ("bind: { wh|o: who }", "who: node, other", "who"),
        ("bind: { who: wh|o }", "who: node, guide", "who"),
        ("params: { ot|her: '说明' }", "other: int", "other"),
        ("} guard wh|o has C", "who: node, other", "who"),
    ] {
        let source = format!("{action}{tail}");
        assert_eq!(
            marked("definition", &source, &[]),
            location(CURRENT, &action, needle, name.len()),
            "{tail}"
        );
    }
    assert_eq!(
        labels(&format!("{action}bind: {{ who: |")),
        ["who", "guide"]
    );
    assert!(marked("definition", &format!("{action}when: ot|her"), &[]).is_null());
    assert!(marked("definition", &format!("{action}}} guard gu|ide"), &[]).is_null());
    for kind in ["query", "view"] {
        let prefix = format!("{head}{kind} Q(other: int) {{ guide {{ ");
        let names = labels(&format!("{prefix}when: |"));
        assert!(names.iter().any(|n| n == "who") && !names.iter().any(|n| n == "other"));
        let body = labels(&format!("{prefix}}} |"));
        assert!(body.iter().any(|n| n == "scan") && !body.iter().any(|n| n == "guide"));
        assert_eq!(labels(&format!("{prefix}hi|")), ["hide_empty"]);
    }
    assert_eq!(labels("pack p @1 gui|"), ["guide"]);
    assert_eq!(labels("pack p @1 guide { ent|"), ["entry"]);
    assert_eq!(labels(&format!("{action}con|")), ["confirm"]);
    assert_eq!(labels(&format!("{action}af|")), ["after"]);
    let outline = request("textDocument/documentSymbol", head, 0, &[]);
    assert_eq!(outline[1]["name"], "guide");
    assert_eq!(outline[1]["children"][1]["detail"], "guide: bool");
}

#[test]
fn top_level_entities_share_only_prior_initialize_bindings() {
    let head = "pack p @1\ncomponent Unit on node { name: str, next: node }\n\
                component Extra on node {}\ncomponent Uses on edge { operation: str }\n\
                fn key() -> str { return 'x' }\n";
    let src = format!("{head}node store {{}}\nnode writer id key() {{ Unit {{ name: key(), next: store }} Extra {{}} }}\n\
                       edge publish from writer to store {{ Uses {{ operation: 'commit' }} }}\nnode later {{}}");
    let outline = request("textDocument/documentSymbol", &src, 0, &[]);
    assert_eq!(outline[5]["name"], "store");
    assert_eq!(outline[6]["kind"], 13);
    assert_eq!(outline[7]["detail"], "publish: edge");
    for (needle, marked_text, target, len) in [
        ("id key", "id k|ey", "key() ->", 3),
        ("from writer", "from wr|iter", "writer id", 6),
        ("to store", "to st|ore", "store {}", 5),
        ("next: store", "next: st|ore", "store {}", 5),
        ("Extra {}", "Ex|tra {}", "Extra on", 5),
        ("Uses {", "Us|es {", "Uses on", 4),
        ("operation: '", "oper|ation: '", "operation: str", 9),
    ] {
        assert_eq!(
            marked("definition", &src.replace(needle, marked_text), &[]),
            location(CURRENT, &src, target, len),
            "{needle}"
        );
    }
    for needle in ["key() { Unit", "key(), next", "store } Extra"] {
        let values = labels(&src.replace(needle, &format!("|{needle}")));
        for name in ["store", "key", "match"] {
            assert!(values.iter().any(|v| v == name), "{needle}: {values:?}");
        }
        assert!(!values
            .iter()
            .any(|v| matches!(v.as_str(), "writer" | "publish" | "later")));
    }
    for name in ["publish", "later"] {
        assert!(marked(
            "definition",
            &src.replace("to store", &format!("to |{name}")),
            &[]
        )
        .is_null());
    }
    assert_eq!(
        labels(&format!("{src} edge another from publish.|")),
        ["source", "target"]
    );
    let action = format!("{src} action A() requires write {{ check ");
    assert!(labels(&format!("{action}sto|")).is_empty());
    assert!(marked("definition", &format!("{action}st|ore"), &[]).is_null());
    assert!(labels("pack p @1 gr|").is_empty());
    for (tail, expected) in [
        ("n", vec!["node"]),
        ("node a {} ed", vec!["edge"]),
        ("node a ", vec!["id"]),
        ("edge e ", vec!["from"]),
        ("edge e from a ", vec!["to"]),
        ("edge e from a to b ", vec!["id"]),
        ("node a { Un", vec!["Unit"]),
        ("node a { Unit { name: 'x', ", vec!["next"]),
        ("node a { Unit {} Ex", vec!["Extra"]),
    ] {
        assert_eq!(labels(&format!("{head}{tail}|")), expected, "{tail}");
    }
}

#[test]
fn entity_component_records_reuse_qualified_references() {
    let lib = "pack lib.ui @1 component Card on node { title: str }";
    let deps = [(DEP, lib)];
    let head = "pack p @1 use lib.ui @1 node a { ";
    let src = format!("{head}lib.ui::Card {{ title: 'hi' }} }}");
    for (needle, target, len) in [("Card", "Card on", 4), ("title", "title: str", 5)] {
        let input = src.replace(needle, &format!("|{needle}"));
        assert_eq!(
            marked("definition", &input, &deps),
            location(DEP, lib, target, len)
        );
    }
    let items = marked("completion", &format!("{head}|}}"), &deps);
    assert_eq!(items[0]["label"], "lib.ui::Card");
    let fields = marked(
        "completion",
        &format!("{head}lib.ui::Card {{ |}} }}"),
        &deps,
    );
    assert_eq!(fields[0]["textEdit"]["newText"], "title: ");
    let tokens = request("textDocument/semanticTokens/full", &src, 0, &[]);
    let name = src.find("a {").unwrap();
    assert_eq!(
        tokens["data"],
        json!([
            0,
            name,
            1,
            3,
            0,
            0,
            src.find("Card").unwrap() - name,
            4,
            1,
            0
        ])
    );
    assert!(marked(
        "definition",
        &format!("{head}lib.ui::Card {{ title: |hidden }} }}"),
        &[(DEP, "pack lib.ui @1 node hidden {}")]
    )
    .is_null());
}

#[test]
fn native_math_signature_and_completion() {
    let math = include_str!("../../../../packs/std/math/blueprint.mw");
    let deps = [("file:///math.mw", math)];
    let head = "pack demo @1 use std.math @1 fn f(x: float) -> float { return std.math::";
    let items = marked("completion", &format!("{head}hyp|"), &deps);
    assert_eq!(items[0]["textEdit"]["newText"], "hypot(${1:x}, ${2:y})");
    let args = marked("signatureHelp", &format!("{head}hypot(1.5e-2, |"), &deps);
    assert_eq!(args["activeParameter"], 1);
    assert_eq!(
        args["signatures"][0]["label"],
        "native fn hypot(x: float, y: float) -> float"
    );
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
    let call = format!("{example}std.inventory::ow|");
    assert_eq!(labels(&call), ["owns"]);
    let items = marked("completion", &call, &visible);
    assert_eq!(
        items[0]["textEdit"]["newText"],
        "owns(${1:actor}, ${2:item})"
    );
    assert_eq!(
        items[0]["textEdit"]["range"],
        range(&call, call.find('|').unwrap() - 2, call.find('|').unwrap())
    );
    let modified = INVENTORY.replacen(
        "owns(actor: node, item: node)",
        "owns(actor: node, itemRef: node)",
        1,
    );
    let result = marked("completion", &call, &[(DEP, &modified)]);
    assert_eq!(
        result[0]["textEdit"]["newText"],
        "owns(${1:actor}, ${2:itemRef})"
    );
    let label = format!("{example}std.inventory::ow|ns(actor, item)");
    let expected = INVENTORY.find("owns(actor:").unwrap();
    assert_eq!(
        marked("definition", &label, &visible)["range"],
        range(INVENTORY, expected, expected + 4)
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
fn forward_recovery_positional_and_nested_calls() {
    let src="pack p @1 action Test(x: node) requires write { guard owns(x, |) }\nfn owns(z: node, a: node) -> bool { return z == a }";
    let suggestions = labels(src);
    assert!(suggestions.contains(&"x".into()));
    assert!(suggestions.contains(&"owns".into()));
    assert!(!suggestions.iter().any(|s| s.ends_with(':')));
    let nested = src.replace("x, |", "match { owns(x, x) => x, _ => x }, |");
    let help = marked("signatureHelp", &nested, &[]);
    assert_eq!(help["activeParameter"], 1);
    assert_eq!(
        help["signatures"][0]["label"],
        "fn owns(z: node, a: node) -> bool"
    );
    let incomplete = src.replace("x, |) }", "x, |");
    assert!(labels(&incomplete).contains(&"x".into()));
}

#[test]
fn mw02_functions_match_and_chinese_ranges() {
    let head = "pack p @1\r\ncomponent 钱包 on node { 余额: int }\n\
        fn 足够(账户: node, 申请分: int) -> bool { return 账户:钱包.余额 >= 申请分 }\n\
        fn 提示() on 钱包 -> str { return match { self:钱包.余额 > 0 => '好', _ => '空' } }\n";
    let top = labels(&format!("{head}|"));
    assert!(top.contains(&"fn".into()));
    assert!(!top
        .iter()
        .any(|s| matches!(s.as_str(), "predicate" | "capability" | "property")));
    let expr = format!("{head}fn 结果(账户: node) -> str {{ return ");
    let names = labels(&format!("{expr}|"));
    for word in ["足够", "match", "exists", "账户"] {
        assert!(names.iter().any(|s| s == word));
    }
    for word in ["提示", "self", "choose"] {
        assert!(!names.iter().any(|s| s == word));
    }
    let call = format!("{expr}match {{ 足够(账户, 10) => 账户:钱包.提|示(), _ => '空' }} }}");
    assert_eq!(
        marked("definition", &call, &[]),
        location(CURRENT, head, "提示()", "提示".len())
    );
    let item = &marked("completion", &call, &[])[0];
    assert_eq!(item["textEdit"]["newText"], "提示");
    assert_eq!(
        item["textEdit"]["range"]["end"]["character"]
            .as_u64()
            .unwrap()
            - item["textEdit"]["range"]["start"]["character"]
                .as_u64()
                .unwrap(),
        2
    );
    assert_eq!(
        marked("completion", &format!("{expr}账户:钱包.提|"), &[])[0]["textEdit"]["newText"],
        "提示()"
    );
    assert!(labels(&format!("{expr}match 账户:钱包.余额 {{ 0 => '空', |")).contains(&"_".into()));
}

#[test]
fn variant_patterns_bind_only_in_the_selected_expression() {
    let head = "pack p @1 fn image(x: str) -> str { return x }\n\
        fn describe(media: Media) -> str { return image(match media { ";
    let arm = format!("{head}.image(image) => ");
    let body = format!("{arm}image(image.url), .video(video) => str(video.seconds) }}) }}");
    assert!(mw::analyze_source(&body).diagnostics.is_empty());
    for (needle, target) in [
        ("image) =>", "image) =>"),
        ("image.url", "image) =>"),
        ("video.seconds", "video) =>"),
        ("image(image.url)", "image(x:"),
    ] {
        let input = body.replace(needle, &format!("|{needle}"));
        assert_eq!(
            marked("definition", &input, &[]),
            location(CURRENT, &body, target, 5)
        );
    }
    assert!(marked(
        "definition",
        &format!("{head}.im|age(image) => image.url"),
        &[]
    )
    .is_null());
    assert!(marked("signatureHelp", &format!("{head}.image(|"), &[]).is_null());
    assert!(
        marked("hover", &body.replace("image.url", "im|age.url"), &[])["contents"]["value"]
            .as_str()
            .unwrap()
            .starts_with("let image")
    );
    assert_eq!(
        marked("signatureHelp", &format!("{arm}image(|"), &[])["activeParameter"],
        0
    );
    let nested = format!("{arm}match media {{ .video(clip) => {{ a: 1, b: ");
    let names = labels(&format!("{nested}|"));
    assert!(names.contains(&"clip".into()) && names.contains(&"image".into()));
    let sibling = format!("{nested}clip.seconds }}, _ => ");
    assert!(marked("definition", &format!("{sibling}cl|ip"), &[]).is_null());
    assert_eq!(
        marked("definition", &format!("{sibling}im|age"), &[]),
        location(CURRENT, &arm, "image) =>", 5)
    );
    assert!(marked("definition", &format!("{arm}image.url, _ => im|age"), &[]).is_null());
}

#[test]
fn action_match_blocks_and_sibling_scopes() {
    for declaration in [
        "action A() requires write",
        "action A() on C requires write",
        "on E",
    ] {
        let head = format!("pack p @1 {declaration} {{ ");
        assert_eq!(labels(&format!("{head}ma|")), ["match"]);
        let arm = format!("{head}match {{ true => {{ ");
        let names = labels(&format!("{arm}|"));
        assert!(names.contains(&"match".into()) && names.contains(&"check".into()));
        assert!(!names.iter().any(|s| matches!(s.as_str(), "guard" | "_")));
        let next = format!("{arm}let hidden = true check hidden }}, ");
        assert!(marked("definition", &format!("{next}hid|den => {{}}"), &[]).is_null());
        assert_eq!(
            marked("completion", &format!("{next}_|"), &[])[0]["textEdit"]["newText"],
            "_ => { $0 }"
        );
    }
    let head = "pack p @1 action A(media: Media) requires write { let outer = true match media { ";
    let arm = format!("{head}.image(photo) => {{ let url = photo.url node local {{}} check ");
    assert_eq!(
        marked("definition", &arm.replace("photo.url", "ph|oto.url"), &[]),
        location(CURRENT, &arm, "photo)", 5)
    );
    let inside = labels(&format!("{arm}|"));
    let next = format!("{arm}outer }}, .video(clip) => {{ check ");
    let sibling = labels(&format!("{next}|"));
    let after = labels(&format!("{next}outer }} }} check |"));
    for name in ["photo", "url", "local"] {
        assert!(inside.iter().any(|s| s == name));
        assert!(!sibling.iter().chain(&after).any(|s| s == name));
    }
    assert!(sibling.contains(&"clip".into()) && !after.contains(&"clip".into()));
    assert!(after.contains(&"outer".into()));
    let record = labels(&format!(
        "{head}.image(photo) => {{ let v = match media {{ _ => {{ |"
    ));
    assert!(!record.iter().any(|s| matches!(s.as_str(), "check" | "_")));
}

const GRAPH: &str = "pack p @1\ncomponent 钱包 on node { 余额: int }\n\
    component 审核授权 on edge indexed { 启用: bool, 上限: int }\n\
    action 审核(申请人: node, 商家: node, 编号: str) requires write {\n";

#[test]
fn entity_statements_let_records_and_guard() {
    for (tail, word) in [
        ("", "let"),
        ("let 等待 = ", "random"),
        ("", "node"),
        ("", "edge"),
        ("guard true ", "else"),
        ("node 账户 ", "id"),
        ("node 账户 id ", "编号"),
        ("node 账户 id 编号 {} ", "check"),
        ("edge 授权 ", "from"),
        ("edge 授权 from ", "申请人"),
        ("edge 授权 from 申请人 ", "to"),
        ("edge 授权 from 申请人 to ", "商家"),
        ("edge 授权 from 申请人 to 商家 ", "id"),
        ("edge 授权 from 申请人 to 商家 { ", "审核授权"),
        ("guard exists 申请人 -[:审核授权]-> 商家 ", "where"),
        ("for 授权 ", "in"),
        ("for 授权 in 申请人 -> 审核授权 ", "scan"),
        ("for 授权 in 申请人 -> 审核授权 scan 3 ", "limit"),
    ] {
        let names = labels(&format!("{GRAPH}{tail}|"));
        assert!(names.iter().any(|s| s == word), "{tail}: {names:?}");
    }
    assert!(labels(&format!("{GRAPH}cre|")).is_empty());
    let node = format!("{GRAPH}guard true else '无权限'\nlet 金额 = 100\nnode 账户 id ");
    assert!(!labels(&format!("{node}|")).contains(&"账户".into()));
    assert_eq!(labels(&format!("{node}编号 {{}} patch 账|")), ["账户"]);
    let start = format!("{node}编号 {{ 钱包 {{ ");
    assert_eq!(labels(&format!("{start}|")), ["余额"]);
    assert!(!labels(&format!("{start}余额: |")).contains(&"账户".into()));
    let bind = format!("{start}余额: 金额 }} }}\nedge 授权 from 申请人 to 账户 id ");
    assert!(!labels(&format!("{bind}|")).contains(&"授权".into()));
    let edge = format!("{bind}编号 {{ 审核授权 {{ ");
    assert_eq!(labels(&format!("{edge}启用: true, |")), ["上限"]);
    let values = labels(&format!("{edge}上限: |"));
    assert!(values.contains(&"金额".into()) && !values.contains(&"授权".into()));
    let body = format!("{edge}启用: true, 上限: 金额 }} }}\ncheck ");
    for (expr, needle, word) in [
        ("金|额", "金额 =", "金额"),
        ("账|户", "账户 id", "账户"),
        ("授|权", "授权 from", "授权"),
    ] {
        assert_eq!(
            marked("definition", &format!("{body}{expr}"), &[]),
            location(CURRENT, &body, needle, word.len())
        );
    }
    assert_eq!(
        marked("definition", &format!("{edge}上|限: 金额"), &[]),
        location(CURRENT, GRAPH, "上限: int", "上限".len())
    );
    assert_eq!(labels(&format!("{body}授权.|")), ["source", "target"]);
    assert!(labels(&format!("{body}账户.|")).is_empty());
}

#[test]
fn reaction_entity_expressions_and_later_patch() {
    let head = "pack p @1 component Route on edge { open: bool }\n\
        event Link(a: node, b: node, route_id: str) on Link {\n\
        node hall id \"hall\" {}\n";
    let edge = format!(
        "{head}edge door from event.a to event.b id event.route_id {{ Route {{ open: true }} }}\n"
    );
    let patch = format!("{edge}patch door:Route {{ open: false }}\n");
    assert!(mw::parse(&format!("{patch}}}")).is_ok());
    for field in ["a", "b", "route_id"] {
        let input = patch.replace(&format!("event.{field}"), "event.|");
        assert_eq!(labels(&input), ["a", "b", "route_id"]);
    }
    assert_eq!(labels(&format!("{edge}p|")), ["patch"]);
    assert_eq!(labels(&format!("{edge}patch door:Route {{ |")), ["open"]);
    assert_eq!(
        marked(
            "definition",
            &patch.replace("patch door", "patch do|or"),
            &[]
        ),
        location(CURRENT, &edge, "door from", 4)
    );
    let targets = labels(&format!("{patch}patch |"));
    assert!(targets.contains(&"door".into()) && targets.contains(&"hall".into()));
    assert_eq!(
        labels(&format!("{patch}check door.|")),
        ["source", "target"]
    );
    assert_eq!(labels(&format!("{head}edge e from event.to |")), ["to"]);
    assert_eq!(
        labels(&format!("{head}edge e from event.to to event.id |")),
        ["id"]
    );
}

#[test]
fn loop_entities_bind_after_their_body_and_stay_in_scope() {
    let outer = format!("{GRAPH}node 外部 {{}} for 关系 in 商家 -> 审核授权 scan 3 limit 2 {{ ");
    assert_eq!(labels(&format!("{outer}no|")), ["node"]);
    let inner = format!("{outer}node 局部 {{ 钱包 {{ 余额: 1 }} }} edge 新边 from 关系.source() to 局部 {{ 审核授权 {{ 启用: true, 上限: 2 }} }} ");
    assert_eq!(
        labels(&format!("{inner}check 新边.|")),
        ["source", "target"]
    );
    assert_eq!(
        marked("definition", &inner.replace("to 局部", "to 局|部"), &[]),
        location(CURRENT, &inner, "局部 {", "局部".len())
    );
    let after = labels(&format!("{inner}}} check |"));
    assert!(after.contains(&"外部".into()));
    assert!(!after
        .iter()
        .any(|s| matches!(s.as_str(), "关系" | "局部" | "新边")));
}

#[test]
fn collection_candidates_keep_outer_parameters_and_end_with_the_projection() {
    let head = "pack p @1 component Lot on node { qty: int } fn total(cap: int) -> int { return sum item has Lot where ";
    for suffix in ["|", "item:Lot.qty < cap { |"] {
        let names = labels(&format!("{head}{suffix}"));
        assert!(
            names.contains(&"cap".into()) && names.contains(&"item".into()),
            "{names:?}"
        );
    }
    assert_eq!(
        marked(
            "definition",
            &format!("{head}it|em:Lot.qty < cap {{ 1 }} }}"),
            &[]
        ),
        location(CURRENT, head, "item has", "item".len())
    );
    let after = labels(&format!("{head}true {{ 1 }} + |"));
    assert!(after.contains(&"cap".into()) && !after.contains(&"item".into()));
}

#[test]
fn mw02_edge_scopes_and_builtin_endpoints() {
    let chained = "pack p @1 component C on node { link: edge } fn 读取(n: node) -> edge { return n:C.link } fn 终点(n: node) -> node { return ";
    for receiver in ["n:C.link", "读取(n)"] {
        assert_eq!(
            labels(&format!("{chained}{receiver}.|")),
            ["source", "target"]
        );
    }
    let filter = format!("{GRAPH}guard exists 申请人 -[授权:审核授权]-> 商家 where ");
    let names = labels(&format!("{filter}|"));
    for word in ["申请人", "商家", "授权"] {
        assert!(names.iter().any(|s| s == word), "{names:?}");
    }
    assert!(!names.contains(&"edge".into()));
    assert_eq!(
        marked("definition", &format!("{filter}授|权:审核授权.启用"), &[]),
        location(CURRENT, &filter, "授权:", "授权".len())
    );
    assert!(!labels(&format!("{filter}true guard |")).contains(&"授权".into()));
    assert!(!labels(&format!(
        "{GRAPH}guard (exists 申请人 -[授权:审核授权]-> 商家 where true) and |"
    ))
    .contains(&"授权".into()));
    for dir in ["->", "<-"] {
        let body = format!(
            "{GRAPH}for 关系 in 商家 {dir} 审核授权 scan 3 limit 2 {{ let 局部 = true check "
        );
        assert_eq!(labels(&format!("{body}关系.|")), ["source", "target"]);
        assert_eq!(
            marked("definition", &format!("{body}关|系.target()"), &[]),
            location(CURRENT, &body, "关系 in", "关系".len())
        );
        let outside = labels(&format!("{body}局部 }} check |"));
        assert!(!outside
            .iter()
            .any(|s| matches!(s.as_str(), "关系" | "局部" | "node")));
    }
    let head = "pack p @1 component 连接 on edge {} fn 终点(引用: ref, 关系: edge) on 连接 -> node { return ";
    assert_eq!(labels(&format!("{head}self.|")), ["source", "target"]);
    assert!(labels(&format!("{head}引用.|")).is_empty());
    let endpoint = format!("{head}关系.tar|get() }}");
    assert!(marked("definition", &endpoint, &[]).is_null());
    assert!(marked("hover", &endpoint, &[])
        .to_string()
        .contains("edge.target() -> node"));
    assert_eq!(
        marked("signatureHelp", &format!("{head}关系.target(|) }}"), &[])["signatures"][0]["label"],
        "edge.target() -> node"
    );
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
    let dep="pack lib @1 component Bad on node { partial: str, \ncomponent Real on node { value: int }\nfn extra() on Real -> int { return 1 }";
    let input = "pack here @1 use lib @1 fn p(n: node) -> int { return n:lib::|";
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
    let head = "pack p @1\r\n// 角色🙂\r\ncomponent Same on node { value: int = 1, check Positive: value > 0 }\n\
              event Same(value: node)\nfn value() on Same -> int { return 2 }\n\
              fn Same(value: node) -> bool { return value has Same }\n";
    for (expr, needle, len) in [
        ("on S|ame {}", "Same(value: node)\nfn", 4),
        (
            "on Same { check event.va|lue has Same }",
            "value: node)\nfn",
            5,
        ),
        ("on Same { check event.value has S|ame }", "Same on node", 4),
        (
            "on Same { check S|ame(event.value) }",
            "Same(value: node) ->",
            4,
        ),
        (
            "on Same { check Same(event.va|lue) }",
            "value: node)\nfn",
            5,
        ),
    ] {
        assert_eq!(
            marked("definition", &format!("{head}{expr}"), &[]),
            location(CURRENT, head, needle, len)
        );
    }
    // A field and function sharing an owner are ambiguous, even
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
    let start = head.find("value: int =").unwrap();
    assert_eq!(
        outline[1]["children"][0]["range"],
        range(head, start, start + "value: int = 1".len())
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
    let test = format!("{header}fn a(item: node) -> bool {{ return item:");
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
    let incomplete = format!("{header}fn test(x: node) -> bool {{ return std.inventory::owns(x, |");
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
    let input = "pack p @1 use dep @1 fn test(n: node) -> node { return n:dep::C.|";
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
        "fn t() -> str { return 'x:C.|",
        "fn t() -> str { return \"x:C.|\"",
        "fn t() -> str { return '\\x\ncomponent X on node {} x:C.|",
    ] {
        assert!(labels(&format!("{prefix}{bad}")).is_empty());
    }
    let tail="node root { C { value: 'x' } } action T(n: node) requires write { guard owns(n, n) else '无权限' let 标记 = match { true => n, _ => n } node hall id 'hall' {} edge 关系 from n to 标记 id 'id' { Friend {} } for node in n -> Friend via edge has C where node has C scan 2 limit 2 { set node:C.value = n:C.value } }";
    for t in mw::lex(tail).unwrap() {
        let part = format!("{prefix}{}", &tail[..t.span.start]);
        let outline = request("textDocument/documentSymbol", &part, 0, &[]);
        assert_eq!(outline[1]["name"], "C");
        for method in ["completion", "hover", "definition", "signatureHelp"] {
            marked(method, &format!("{part}|"), &[]);
        }
    }
}
