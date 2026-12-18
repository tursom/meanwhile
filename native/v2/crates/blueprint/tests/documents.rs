use meanwhile_blueprint::{ActionPlan, ActionStmt, BlueprintDoc};
use meanwhile_model::{ActionPerm, CompTypeId};
const STD: [&str; 4] = [
    include_str!("../../../../../schema/blueprints/std.time_stepped.json"),
    include_str!("../../../../../schema/blueprints/std.time_wall.json"),
    include_str!("../../../../../schema/blueprints/std.spatial.json"),
    include_str!("../../../../../schema/blueprints/std.speech.json"),
];
const KM: [&str; 2] = [
    include_str!("../../../../../packs/km/api/blueprint.yaml"),
    include_str!("../../../../../packs/km/collab/blueprint.yaml"),
];
#[test]
fn roundtrip_six_documents() {
    let std_docs = STD.into_iter().map(BlueprintDoc::from_json);
    let km_docs = KM.into_iter().map(BlueprintDoc::from_yaml);
    for doc in std_docs.chain(km_docs) {
        let doc = doc.unwrap();
        assert_eq!(doc.pack.version, 1);
        let bytes = doc.canonical_bytes();
        assert_eq!(
            BlueprintDoc::from_json(std::str::from_utf8(&bytes).unwrap())
                .unwrap()
                .canonical_bytes(),
            bytes
        );
        assert_eq!(
            BlueprintDoc::from_yaml(&serde_yaml::to_string(&doc).unwrap())
                .unwrap()
                .canonical_bytes(),
            bytes
        );
    }
    let doc = BlueprintDoc::from_json(STD[0]).unwrap();
    assert_eq!(doc.indexes["stepped_due"].name, "stepped_due");
}
#[test]
fn strict_nested_decoding() {
    let yaml = r#"format: meanwhile.blueprint/2
pack: {id: demo, version: 1}
components:
  Counter:
    target: node
    fields:
      count: {type: int}
actions:
  Tick:
    required_perm: write
    body:
      - op: step_loop
        clock: counter
        target: '1'
        component: Counter
        field: count
        index: due
        body: []
"#;
    let doc = BlueprintDoc::from_yaml(yaml).unwrap();
    let span = doc.span("components.Counter.fields.count");
    assert_eq!((span.line, span.col), (7, 7));
    for (source, bad) in [
        ("target: node", "target: node\n    typo: true"),
        ("op: step_loop", "op: step_loop\n        xx: a"),
        ("type: int", "type: int, extra: true"),
        ("blueprint/2", "blueprint/1"),
        ("version: 1", "version: 1, owner: z"),
    ] {
        assert!(
            BlueprintDoc::from_yaml(&yaml.replace(source, bad)).is_err(),
            "{bad}"
        );
    }
    assert!(BlueprintDoc::from_yaml(&format!("{yaml}extra: a")).is_err());
}

#[test]
fn creation_fields_and_compiled_component_keys_roundtrip() {
    let bare: ActionStmt = serde_json::from_str(r#"{"op":"create_node","id":"key"}"#).unwrap();
    assert!(
        matches!(bare, ActionStmt::CreateNode { bind: None, components, .. } if components.is_empty())
    );
    for bad in [
        r#"{"op":"create_edge","id":"key","from":"a","to":"b"}"#,
        r#"{"op":"create_node","id":"key","from":"a"}"#,
        r#"{"op":"create_node","id":"key","components":{"N":{},"N":{}}}"#,
        r#"{"op":"delete_edge","target":"e","bind":"x"}"#,
    ] {
        assert!(serde_json::from_str::<ActionStmt>(bad).is_err());
    }

    let plan = ActionPlan {
        params: Default::default(),
        required_perm: ActionPerm::Write,
        guards: vec![],
        body: vec![ActionStmt::CreateEdge {
            id: 1,
            bind: Some("link".into()),
            from: 2,
            to: 3,
            components: [(CompTypeId(128), [("weight".into(), 4)].into())].into(),
        }],
    };
    let json = serde_json::to_string(&plan).unwrap();
    let restored: ActionPlan = serde_json::from_str(&json).unwrap();
    assert_eq!(serde_json::to_string(&restored).unwrap(), json);
    let yaml = serde_yaml::to_string(&plan).unwrap();
    let restored: ActionPlan = serde_yaml::from_str(&yaml).unwrap();
    assert_eq!(serde_json::to_string(&restored).unwrap(), json);
}

#[test]
fn cbor_rejects_bad_lengths_and_trailing_bytes() {
    let bytes = b"\xa2fformatumeanwhile.blueprint/2dpack\xa2bidaxgversion\x01";
    assert_eq!(BlueprintDoc::from_cbor(bytes).unwrap().pack.id, "x");
    for n in 0..bytes.len() {
        assert!(BlueprintDoc::from_cbor(&bytes[..n]).is_err());
    }
    assert!(BlueprintDoc::from_cbor(&[bytes.as_slice(), b"x"].concat()).is_err());
    assert!(BlueprintDoc::from_cbor(b"\xa2aid\x00\x00\x00\x00ai\x01").is_err());
}

#[test]
fn evolution_sections_are_strict_and_absent_from_legacy_bytes() {
    let header = "format: meanwhile.blueprint/2\npack: {id: demo, version: 2}\n";
    let legacy = BlueprintDoc::from_yaml(header).unwrap().canonical_bytes();
    let empty =
        BlueprintDoc::from_yaml(&format!("{header}migrations: []\ninstallation: null")).unwrap();
    assert_eq!(empty.canonical_bytes(), legacy);
    let body = r#"migrations:
  - id: convert
    from: 1
    to: 2
    params: {x: {type: int}}
    steps: [{op: transform_component, component: C, fields: {a: old.a}}]
    assertions: [{component: C, expr: 'new.a >= 0'}]
installation:
  steps: [{op: attach_component, component: C, target: node, select: 'true', fields: {a: '1'}}]
"#;
    let source = format!("{header}{body}");
    let doc = BlueprintDoc::from_yaml(&source).unwrap();
    let bytes = doc.canonical_bytes();
    let json = std::str::from_utf8(&bytes).unwrap();
    assert_eq!(
        BlueprintDoc::from_json(json).unwrap().canonical_bytes(),
        bytes
    );
    assert!(
        BlueprintDoc::from_json(&json.replace(r#""a":"old.a""#, r#""a":"old.a","a":"1""#)).is_err()
    );
    for (old, bad) in [
        ("to: 2", "to: 2\n    typo: 0"),
        ("x: {type: int}", "x: {type: int}, x: {type: str}"),
        ("a: old.a", "a: old.a, a: params.x"),
        (
            "op: transform_component",
            "op: transform_component, drop_fields: [a]",
        ),
        ("op: attach_component", "op: transform_component"),
        ("target: node", "target: node, overwrite: true"),
        ("expr: 'new.a >= 0'", "expr: 'new.a >= 0', skip: true"),
    ] {
        assert!(
            BlueprintDoc::from_yaml(&source.replace(old, bad)).is_err(),
            "{bad}"
        );
    }
}
