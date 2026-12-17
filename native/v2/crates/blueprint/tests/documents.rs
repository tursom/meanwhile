use meanwhile_blueprint::BlueprintDoc;
const FIXTURES: [&str; 6] = [
    include_str!("../../../../../packs/std/time_stepped/blueprint.yaml"),
    include_str!("../../../../../packs/std/time_wall/blueprint.yaml"),
    include_str!("../../../../../packs/rpg/spatial/blueprint.yaml"),
    include_str!("../../../../../packs/rpg/speech/blueprint.yaml"),
    include_str!("../../../../../packs/km/api/blueprint.yaml"),
    include_str!("../../../../../packs/km/collab/blueprint.yaml"),
];
#[test]
fn roundtrip_six_documents() {
    for src in FIXTURES {
        let doc = BlueprintDoc::from_yaml(src).unwrap();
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
    let doc = BlueprintDoc::from_yaml(FIXTURES[0]).unwrap();
    assert_eq!(doc.indexes["stepped_due"].name, "stepped_due");
    assert_eq!(doc.span("components.SteppedClock.fields.now").line, 7);
}
#[test]
fn strict_nested_decoding() {
    for (source, bad) in [
        ("target: node", "target: node\n    typo: true"),
        ("op: step_loop", "op: step_loop\n        xx: a"),
        ("type: int", "type: int, extra: true"),
        ("blueprint/2", "blueprint/1"),
        ("version: 1", "version: 1, owner: z"),
    ] {
        assert!(
            BlueprintDoc::from_yaml(&FIXTURES[0].replace(source, bad)).is_err(),
            "{bad}"
        );
    }
    assert!(BlueprintDoc::from_yaml(&format!("{}\nextra: a", FIXTURES[0])).is_err());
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
