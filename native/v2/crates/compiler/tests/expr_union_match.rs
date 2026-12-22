#![forbid(unsafe_code)]

use meanwhile_blueprint::{mw, BlueprintDoc, ExprOp::*, ExprPlan, PureBuiltin, Reg};
use meanwhile_compiler::compile_pack_set;
use meanwhile_model::{ErrorCode, KernelError};

fn expression(source: &str) -> Result<ExprPlan, KernelError> {
    // Use explicit keys unrelated to record names. The compiler must validate
    // the wire form even without the source frontend or an actual call site.
    let mut doc = BlueprintDoc::from_yaml(
        r#"format: meanwhile.blueprint/2
pack: {id: demo, version: 1}
value_types:
  Still: {fields: {url: {type: str}}}
  Clip: {fields: {seconds: {type: int}, cover: {type: Media}}}
value_unions:
  Media: {image: Still, video: Clip}
components:
  Card: {target: node, fields: {preview: {type: Media}}}
predicates:
  Describe:
    params: {subject: Media, maybe: 'optional(Media)', picture: Still, title: str}
    expr: 'false'
  Url:
    params: {picture: Still}
    expr: '__mw_member(picture, "url")'
"#,
    )
    .unwrap();
    doc.predicates.get_mut("Describe").unwrap().expr = source.into();
    let plan = compile_pack_set(&[doc]).map_err(|mut errors| errors.remove(0))?;
    Ok(plan.expr_plans[0].clone())
}

#[test]
fn subject_is_read_once_and_projections_are_guarded() {
    let plan = expression(
        r#"__mw_match(get(node, Card.preview),
             __mw_case(__mw_variant("image", "item")), item.url + Url(item),
             __mw_case(__mw_variant("video", "item")), str(__mw_member(item, "seconds")))"#,
    )
    .unwrap();
    assert_eq!(plan.fields, ["preview"]);
    assert_eq!(
        plan.ops
            .iter()
            .filter(|op| matches!(op, GetField(..)))
            .count(),
        1
    );
    let tests: Vec<_> = plan
        .ops
        .iter()
        .enumerate()
        .filter_map(|(i, op)| matches!(op, CallBuiltin(_, PureBuiltin::Contains, _)).then_some(i))
        .collect();
    assert_eq!(tests.len(), 2);
    let mut previous = 0;
    for (pc, key) in tests.into_iter().zip(["image", "video"]) {
        let hit = plan
            .ops
            .iter()
            .position(|op| matches!(op, Member(_, _, k) if k == key))
            .unwrap();
        assert!(previous < pc && pc < hit);
        assert!(plan.ops[pc + 1..hit].iter().any(|op| matches!(op,
            JumpIfTrue(_, target) | JumpIfFalse(_, target) if *target as usize >= hit)));
        previous = hit;
    }
    assert!(matches!(plan.ops.last(), Some(Return(Reg(0)))));
    assert!((plan.max_ops as usize) < plan.ops.len());
}

#[test]
fn nested_arms_keep_outer_bindings_and_join_results() {
    let source = r#"__mw_match(subject,
        __mw_case(__mw_variant("video", "clip")),
            __mw_match(clip.cover,
                __mw_case(__mw_variant("image", "frame")), frame.url + str(clip.seconds),
                __mw_case(), title) + str(clip.seconds),
        __mw_case(), title)"#;
    expression(source).unwrap();
    let conflict = source.replace("frame", "clip");
    let err = expression(&conflict).unwrap_err();
    assert!(err.message.contains("duplicate binding"), "{err}");
    for (from, to) in [
        ("title) +", "frame.url) +"),
        (") + str(clip.seconds)", ") + frame.url"),
        ("frame.url + str(clip.seconds)", "clip.seconds"),
    ] {
        expression(&source.replace(from, to)).expect_err(to);
    }
    expression(&format!("{source} + str(clip.seconds)")).unwrap_err();
}

#[test]
fn malformed_or_unproven_bindings_are_never_usable() {
    let source = r#"__mw_match(subject, __mw_case(__mw_variant("image", "pic")), pic.url, __mw_case(), title)"#;
    expression(source).unwrap();
    for (from, to, expected) in [
        ("subject", "maybe", "non-null named union"),
        ("subject", "picture", "non-null named union"),
        ("subject", "title", "non-null named union"),
        ("image", "still", "unknown union branch"),
        (", __mw_case(), title", "", "non-exhaustive"),
        (
            "__mw_case()",
            "__mw_case(__mw_variant('image', 'other'))",
            "duplicate",
        ),
        (
            "\"pic\"))",
            "\"pic\"), __mw_variant('video', 'clip'))",
            "only pattern",
        ),
        ("pic.url", "pic.seconds", "undeclared field"),
        ("pic.url", "subject.image.url", "undeclared field"),
        ("pic.url", "Url(subject)", "expected Record"),
        ("pic.url", "0", "incompatible types"),
        ("(), title", "(), pic.url", "unknown slot"),
        (
            "(), title",
            "(), title, __mw_case(), title",
            "wildcard must be last",
        ),
        ("\"pic\"", "\"title\"", "duplicate binding"),
        ("\"pic\"", "\"node\"", "invalid binding"),
        ("\"pic\"", "\"bad.name\"", "invalid binding"),
    ] {
        let bad = source.replace(from, to);
        let err = expression(&bad).expect_err(&bad);
        assert!(err.message.contains(expected), "{bad}: {err}");
    }
    for bad in [
        "__mw_payload(subject, 'image')",
        "__mw_member(__mw_payload(subject, 'image'), 'url')",
        "__mw_variant('image', 'pic')",
        "__mw_match(subject, __mw_case('image'), 0, __mw_case(), 1)",
        "__mw_match(subject, __mw_case(__mw_variant('image', 'pic')), 0, __mw_case(), __mw_payload(subject, 'video'))",
    ] {
        expression(bad).expect_err(bad);
    }
}

#[test]
fn cross_pack_union_binding_survives_standard_export_and_inlining() {
    let library = mw::parse(
        "pack catalog @1
         component Image { url: str }
         component Video { seconds: int }
         component Media = Image | Video",
    )
    .unwrap();
    let app = mw::parse(
        r#"pack app @1 use catalog @1
        fn describe(media: catalog::Media) -> str {
            return match media { .image(pic) => pic.url, .video(clip) => str(clip.seconds) }
        }
        view Detail(media: catalog::Media) { project { label: describe(media) } }
    "#,
    )
    .unwrap();
    let wire = [library.blueprint().unwrap(), app.blueprint().unwrap()];
    let plan = meanwhile_compiler::compile_mw(&[library, app]).unwrap();
    assert_eq!(
        plan.pack_digest,
        compile_pack_set(&wire).unwrap().pack_digest
    );
}

#[test]
fn deep_bindings_respect_the_register_limit() {
    let mut body = "0".to_string();
    for i in 0..65 {
        body = format!("__mw_match(subject, __mw_case(__mw_variant('video', 'clip{i}')), {body}, __mw_case(), 1)");
    }
    assert_eq!(
        expression(&body).unwrap_err().code,
        ErrorCode::BudgetExceeded
    );
}
