#![forbid(unsafe_code)]

use meanwhile_blueprint::{mw::parse, ActionStmt, BlueprintDoc};
use meanwhile_compiler::{compile_mw, compile_pack_set};

const MEDIA: &str = include_str!("../../../../../docs/v2/examples/media_match.mw");

#[test]
fn media_match_survives_export_and_rechecks_payload_bindings() {
    let source = parse(MEDIA).unwrap();
    let plan = compile_mw(std::slice::from_ref(&source)).unwrap();
    let doc = BlueprintDoc::from_json(&source.doc.to_string()).unwrap();
    let digest = |d| compile_pack_set(&[d]).unwrap().pack_digest;
    assert_eq!(plan.pack_digest, digest(doc.clone()));
    let mut edited = doc.clone();
    let ActionStmt::Match { arms, .. } = &mut edited.actions.get_mut("Publish").unwrap().body[2]
    else {
        panic!()
    };
    let ActionStmt::Guard { expr } = &mut arms[1][1] else {
        panic!()
    };
    *expr = "true".into();
    assert_ne!(plan.pack_digest, digest(edited));
    for fault in [
        "wrong_key",
        "swapped",
        "undeclared",
        "constant",
        "scope",
        "unbound",
        "empty",
        "type",
    ] {
        let mut broken = doc.clone();
        let body = &mut broken.actions.get_mut("Publish").unwrap().body;
        let ActionStmt::Match { arms, selector } = &mut body[2] else {
            panic!()
        };
        let ActionStmt::Let { name, value } = &mut arms[0][0] else {
            panic!()
        };
        match fault {
            "wrong_key" => *value = value.replace("image", "video"),
            "swapped" => arms.swap(0, 1),
            "undeclared" => *name = "other".into(),
            "constant" => *selector = "0".into(),
            "scope" => {
                let binding = arms[0][0].clone();
                body.push(binding);
            }
            "unbound" => {
                let guard = arms[0][1].clone();
                body.push(guard);
            }
            "empty" => arms.clear(),
            "type" => {
                *selector = "true".into();
                *arms = vec![vec![]];
            }
            _ => unreachable!(),
        }
        assert!(compile_pack_set(&[broken]).is_err(), "{fault}");
    }
}

#[test]
fn action_matches_check_every_arm_without_leaking_locals() {
    let source = r#"pack demo @1
        component Counter on node { count: int }
        event Bump(item: node)
        action Run(item: node, add: bool) requires write {
            match add {
                true => { let n = 1 set item:Counter.count = n },
                false => { let n = 2 set item:Counter.count = n },
            }
            let n = 0
            match { n == 0 => { emit Bump { item } }, _ => {} }
        }
        on Bump { match true { true => {}, false => { check false } } }
    "#;
    let original = parse(source).unwrap();
    let plan = compile_mw(&[original]).unwrap();
    let span = plan
        .source_map
        .values()
        .find(|span| span.rule == "actions.Run.body.0.arms.1.1.value")
        .unwrap();
    assert_eq!(span.line, 7);
    for invalid in [
        source.replace("requires write", "requires read"),
        source.replace("let n = 0", "check n == 1"),
        source.replace("let n = 2", "let n = false"),
        source.replace("false => { let n = 2 set item:Counter.count = n },", ""),
        source.replace("check false", "emit Bump { item: event.item }"),
        source.replace("check false", "check 9"),
    ] {
        if let Ok(doc) = parse(&invalid) {
            assert!(compile_mw(&[doc]).is_err(), "{invalid}");
        }
    }
}

#[test]
fn imported_union_and_wildcard_use_the_same_rules_in_both_positions() {
    let lib = parse("pack assets @1 component Image {url:str} component Video {seconds:int} component Media = Image | Video").unwrap();
    let app = parse(
        r#"pack demo @1 use assets @1
        action Validate(value: assets::Media) requires read {
            match value { .image(img) => { check len(img.url) > 0 }, _ => {} }
            check match value { .video(clip) => clip.seconds > 0, _ => true }
        }"#,
    )
    .unwrap();
    compile_mw(&[lib, app]).unwrap();
}
