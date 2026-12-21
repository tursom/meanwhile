#![forbid(unsafe_code)]

use meanwhile_blueprint::mw::{analyze_source, parse, parse_package};
use meanwhile_blueprint::package::parse_header;
use meanwhile_compiler::{compile_mw, compile_pack_set};

const SOURCE: &str = include_str!("../../../../../docs/v2/examples/api_types.mw");
const SHARED: &str = include_str!("../../../../../docs/v2/examples/api_shared.mw");
const CATALOG: &str = include_str!("../../../../../docs/v2/examples/api_catalog.mw");

fn reject(body: &str, expected: &str) {
    let source = format!("pack demo @1\n{body}");
    let message = match parse(&source) {
        Err(e) => e.message,
        Ok(doc) => compile_mw(&[doc]).unwrap_err().1.message,
    };
    assert!(message.contains(expected), "{body}: {message}");
}

#[test]
fn cross_pack_templates_travel_with_documents_and_keep_their_defining_scope() {
    let shared = parse(SHARED).unwrap();
    let catalog = parse(CATALOG).unwrap();
    assert_eq!(
        shared.doc["value_templates"]["Page"]["body"]["fields"]["items"]["type"],
        "list(T)"
    );
    assert!(shared.doc.get("value_types").is_none());
    assert_eq!(catalog.doc["value_unions"]["Media"]["image"], "Image");
    let second = parse(
        r#"pack second @1 use demo.shared @1
        component Card {title: str}
        component Collection {result: demo.shared::Response<demo.shared::Page<Card>>}
        guide {components: {demo.shared::Page<Card>: {fields:{total:"数量"}}}}
    "#,
    )
    .unwrap();
    let docs = [catalog, second, shared];
    let mut wire = docs
        .iter()
        .map(|d| d.blueprint().unwrap())
        .collect::<Vec<_>>();
    let plan = compile_mw(&docs).unwrap();
    let line = SHARED
        .lines()
        .position(|s| s.contains("check Success"))
        .unwrap()
        + 1;
    assert!(plan.source_map.values().any(|s| s.pack_id == "demo.shared"
        && s.rule.ends_with(".checks.Success")
        && s.line as usize == line));
    let items: Vec<_> = plan
        .value_types
        .values()
        .filter_map(|v| v.fields.get("items").map(|f| f.ty.as_str()))
        .collect();
    assert_eq!(items.len(), 2);
    for expected in ["list(record(second.Card))", "list(record(demo.media.Card))"] {
        assert!(items.contains(&expected));
    }
    assert_eq!(
        plan.value_unions["demo.media.Media"]["video"],
        "demo.media.Video"
    );
    wire.reverse();
    assert_eq!(
        plan.pack_digest,
        compile_pack_set(&wire).unwrap().pack_digest
    );
    wire[0]
        .value_templates
        .get_mut("Response")
        .unwrap()
        .body
        .checks
        .insert("Success".into(), "code == 1".into());
    assert_ne!(
        plan.pack_digest,
        compile_pack_set(&wire).unwrap().pack_digest
    );
    wire[2]
        .value_applications
        .values_mut()
        .next()
        .unwrap()
        .arguments[0] = "second.Card".into();
    assert!(compile_pack_set(&wire).is_err());
}

#[test]
fn caller_visibility_is_not_granted_to_the_rest_of_the_template_package() {
    let library = r#"pack common @1
        fn positive<N:number>(n:N, min:N) -> bool {return n >= min}
        component Entry<T, N:number> {
            component Row {item:T}
            entries: Map<str, Row>, count:N, min:N,
            check Positive: positive<N>(count, min)
        }"#;
    let caller = r#"pack app @1 use common @1
        component Item {id:int}
        component Data on node {entry:common::Entry<Item,int>}
        node n {Data {entry:{entries:{key:{item:{id:1}}}, count:1, min:0}}}"#;
    let compile = |lib: &str, app: &str| compile_mw(&[parse(lib).unwrap(), parse(app).unwrap()]);
    compile(library, caller).unwrap();
    for bad in [
        caller.replace("use common @1", ""),
        caller.replace("Item,int", "Item,str"),
        caller.replace("Item,int", "Missing,int"),
        caller.replace("Item,int", "Item"),
    ] {
        assert!(compile(library, &bad).is_err());
    }
    assert!(compile(
        &format!("{library} component Leak {{ item: app::Item }}"),
        caller
    )
    .is_err());
    assert!(compile(
        &library.replace("count:N", "wrong:app::Item, count:N"),
        caller
    )
    .is_err());
}

#[test]
fn duplicate_union_keys_are_rejected_even_without_mw_source() {
    let raw = r#"{"format":"meanwhile.blueprint/2","pack":{"id":"demo","version":1},
        "value_unions":{"Media":{"image":"Image","image":"Video","video":"Video"}}}"#;
    let invalid = meanwhile_blueprint::BlueprintDoc::from_json(raw).unwrap_err();
    assert!(invalid.message.contains("duplicate field assignment"));
}

#[test]
fn unions_are_explicit_and_require_at_least_one_finite_branch() {
    let defs = "component Image {url:str} component Video {duration:int} component Media = Image | Video component Item on node {media:Media}";
    for (value, expected) in [
        ("{}", "exactly one"),
        ("{unknown:{}}", "unknown union"),
        ("{image:{url:2}}", "expected Str"),
        ("{image:{url:\"a\"},video:{duration:1}}", "exactly one"),
    ] {
        reject(
            &format!("{defs} node n {{Item {{media:{value}}}}}"),
            expected,
        );
    }
    reject(
        &format!("{defs} view V(n:node){{project {{url:n:Item.media.image.url}}}}"),
        "undeclared field",
    );
    reject("component A {} component X = A | A", "duplicate");
    reject("component A {} component X = A", "at least two");
    reject("component A {} component X = A | Missing", "unresolved");
    reject(
        "component A {c:C} component B {c:C} component C = A | B",
        "required value cycle",
    );
    let tree = "pack demo @1 component Leaf {} component Branch {child:Tree} component Tree = Leaf | Branch";
    compile_mw(&[parse(tree).unwrap()]).unwrap();
    reject(
        "view V(k:int, d:Map<str,int>) {project {v:d[k]}}",
        "expected Str",
    );
}

#[test]
fn example_exports_only_reachable_instances_and_resolves_guide_fields() {
    let trace = analyze_source(SOURCE);
    assert!(trace.diagnostics.is_empty());
    assert!(trace
        .items
        .iter()
        .all(|item| item.complete && item.roles.windows(2).all(|r| r[0].0 <= r[1].0)));
    let doc = parse(SOURCE).unwrap();
    let wire = doc.blueprint().unwrap();
    let response = &wire.components["Snapshot"].fields["result"].ty;
    let page = &wire.value_types[response].fields["data"].ty;
    assert_eq!(wire.value_types[page].fields["items"].ty, "list(GameCard)");
    assert_eq!(wire.value_types.len(), 5);
    assert_eq!(
        doc.doc["guide"]["components"][format!("demo.catalog.{page}")]["fields"]["total"],
        "游戏总数"
    );
    assert_eq!(
        doc.doc["guide"]["components"]["demo.catalog.Snapshot::Window"]["fields"]["days"],
        "统计天数"
    );
    let plan = compile_mw(&[doc]).unwrap();
    assert_eq!(
        plan.pack_digest,
        compile_pack_set(&[wire]).unwrap().pack_digest
    );
    assert_eq!(
        plan.value_types["demo.catalog.GameCard"].fields["prices"].ty,
        "map(str,record(demo.catalog.Price))"
    );
    reject(
        "component Game {id:int} guide {components:{Game:{fields:{typo:\"bad\"}}}}",
        "unknown field",
    );
}

#[test]
fn nested_templates_replay_after_the_last_file_and_deduplicate_recursion() {
    let header = parse_header("[package]\nname = \"demo.tree\"\nversion = 1\n").unwrap();
    let uses = (
        "a.mw",
        r#"
        component Index on node { root: Tree<Game>, copy: Tree<Game>, other: Tree<Map<str, [int?]>> }
        node n { Index { root: { item: { id: 1 } }, copy: { item: { id: 2 } }, other: { item: { a: [null, 2] } } } }
    "#,
    );
    let defs = (
        "b.mw",
        r#"
        component Tree<T> { item: T, children: Map<str, Tree<T>> = {} }
        component Unused<T> { item: T }
        component Game { id: int }
    "#,
    );
    let a = parse_package(&header, &[uses, defs]).unwrap();
    let b = parse_package(&header, &[defs, uses]).unwrap();
    assert_eq!(a.doc, b.doc);
    let plan = compile_mw(&[a]).unwrap();
    assert_eq!(plan.value_types.len(), 3);
    for (name, spec) in &plan.value_types {
        if let Some(child) = spec.fields.get("children") {
            assert_eq!(child.ty, format!("map(str,record({name}))"));
        }
    }
}

#[test]
fn qualified_arguments_and_local_definitions_have_distinct_scopes() {
    let lib = parse("pack base @1 component Card { id: int }").unwrap();
    let app = parse(
        r#"pack demo @1 use base @1
        component Card { id: str }
        component Page<T, N: number> { component Row { item:T } rows: [Row], count: N }
        component Index on node { local: Page<Card, int>, imported: Page<base::Card, int> }
        node n { Index {
            local: {rows: [{item: {id: "a"}}], count: 1},
            imported: {rows: [{item: {id: 42}}], count: 1},
        } }
    "#,
    )
    .unwrap();
    assert_eq!(compile_mw(&[lib, app]).unwrap().value_types.len(), 6);
    for (source, expected) in [
        ("component Page<T>{item:T} component Outer{p:Page<Game>, component Game {}}", "local component"),
        ("component Page<T>{component Game {} item:T} component Game {} component Outer {p:Page<Game>}", "local component"),
        ("component Page<T>{item:T} component Page on node {}", "conflicting type"),
        ("component Game {} component Outer {p:base::Page<Game>}", "unresolved reference"),
        ("component Page<T>{item:T} component Data {p:Page<Missing>}", "unknown type Missing"),
        ("component Page<T>{item:int}", "unused type parameter"),
        ("component Pair<T,U>{x:T,y:U} component Data {p:Pair<int>}", "expects 2"),
        ("component Pair<T,N:number>{x:T,y:N} component Data {p:Pair<int,str>}", "requires a number"),
        ("component Loop<T>{x:T,next:Loop<T>} component Data {l:Loop<str>}", "required value cycle"),
        ("component Loop<T>{x:T,next:Loop<[T]>} component Data {l:Loop<int>}", "128 UTF-8 bytes"),
    ] { reject(source, expected); }
}

#[test]
fn open_instances_limit_repeated_large_literal_defaults() {
    // 只有几百个词元，但重放默认字符串后会超过 8 MiB。
    let mut source = format!(
        "component Data<T> {{ item: T, note: str = \"{}\" }}",
        "x".repeat(65536)
    );
    for index in 0..129 {
        source.push_str(&format!(
            " component Row{index} {{ value: Data<Row{index}>? }}"
        ));
    }
    reject(&source, "generic expansion exceeds package byte budget");
}

#[test]
fn map_literals_defaults_and_access_are_checked_against_the_destination() {
    let source = r#"pack demo @1
        enum Mode { ready, paused }
        component Data on node {
            modes: Map<str, Mode> = { main: .ready },
            scores: Map<str, Map<str, int>>,
            missing: Map<str, int>? = null,
        }
        node n { Data { scores: { "a.b": { high: 9 } } } }
        view Read(n: node) { project { best: n:Data.scores["a.b"]["high"], total: len(n:Data.scores) } }
    "#;
    compile_mw(&[parse(source).unwrap()]).unwrap();
    for (from, to, expected) in [
        (".ready", ".unknown", "default"),
        (
            "main: .ready",
            "main: .ready, main: .paused",
            "duplicate map key",
        ),
        ("high: 9", "high: true", "expected Int"),
        ("high: 9", "high: 9, \"high\": 10", "duplicate field"),
        (
            "Map<str, Mode>",
            "Map<int, Mode>",
            "keys must have type str",
        ),
        ("scores[\"a.b\"]", "scores.foo", "non-null value component"),
        ("scores[\"a.b\"]", "missing", "non-null Map"),
    ] {
        reject(&source.replace(from, to)["pack demo @1".len()..], expected);
    }
}
