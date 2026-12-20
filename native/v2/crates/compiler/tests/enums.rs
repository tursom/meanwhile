use meanwhile_blueprint::BlueprintDoc;
use meanwhile_compiler::compile_pack_set;
use meanwhile_model::{ErrorCode, Value};

fn doc(id: &str, body: &str) -> BlueprintDoc {
    BlueprintDoc::from_yaml(&format!(
        "format: meanwhile.blueprint/2\npack: {{id: {id}, version: 1}}\n{body}"
    ))
    .unwrap()
}

const BASE: &str = "enums:
  Status: {values: [pending, done]}
  Slot: {open: true, values: [coat, shoes]}
components:
  Item:
    target: node
    fields:
      slot: {type: Slot, default: coat}
      status: {type: Status, default: pending}
      other: {type: 'list(optional(Slot))', default: [shoes, null]}";

fn extra(id: &str, name: &str, value: &str) -> BlueprintDoc {
    doc(id, &format!("requires: [{{id: test.base, version: 1}}]\nextend_enums:\n  {name}: {{values: [{value}]}}"))
}

#[test]
fn qualified_members_are_merged_before_lowering_and_digest_is_stable() {
    let base = doc("test.base", BASE);
    let mut extension = extra("mod", "test.base.Slot", "helmet");
    extension.actions = doc(
        "mod",
        "actions:
  Equip:
    required_perm: write
    params: {item: 'ref(node)', slot: test.base.Slot}
    guards: [\"slot == 'helmet'\"]
    body:
      - {op: patch, target: item, component: test.base.Item, fields: {slot: slot}}",
    )
    .actions;
    let plan = compile_pack_set(&[extension.clone(), base.clone()]).unwrap();
    assert_eq!(
        plan.pack_digest,
        compile_pack_set(&[base.clone(), extension])
            .unwrap()
            .pack_digest
    );
    assert_ne!(
        plan.pack_digest,
        compile_pack_set(&[base]).unwrap().pack_digest
    );
    assert!(!plan.enums["test.base.Status"].open);
    assert_eq!(plan.enums["test.base.Slot"].values.len(), 3);
    let fields = &plan.comp_schemas[&plan.comp_by_name["test.base.Item"]].fields;
    assert_eq!(fields["other"].ty, "list(optional(test.base.Slot))");
    assert_eq!(
        fields["other"].default_literal().unwrap(),
        Some(Value::List(vec![Value::Str("shoes".into()), Value::Null]))
    );
}

#[test]
fn extensions_require_visible_open_targets_and_unique_members() {
    let base = doc("test.base", BASE);
    for bad in [
        extra("bad", "test.base.Status", "cancelled"),
        extra("bad", "test.base.Missing", "helmet"),
        extra("bad", "Slot", "helmet"),
        extra("bad", "test.base.Slot", "coat"),
        extra("bad", "test.base.Slot", "helmet, helmet"),
        doc("bad", "extend_enums: {test.base.Slot: {values: [hat]}}"),
        doc(
            "bad",
            "queries: {Q: {params: {x: 'list(test.base.Slot)'}, body: []}}",
        ),
    ] {
        let err = compile_pack_set(&[base.clone(), bad])
            .unwrap_err()
            .remove(0);
        assert_eq!(err.code, ErrorCode::SchemaInvalid);
        assert_eq!(err.span.unwrap().pack_id, "bad");
    }
    assert!(compile_pack_set(&[
        base,
        extra("a", "test.base.Slot", "hat"),
        extra("b", "test.base.Slot", "hat")
    ])
    .is_err());
}

#[test]
fn declarations_and_nested_defaults_are_checked() {
    for bad in [
        "str: {values: [ok]}",
        "list: {values: [ok]}",
        "E: {values: []}",
        "E: {values: ['']}",
        "E: {values: [a, a]}",
    ] {
        assert!(compile_pack_set(&[doc("p", &format!("enums: {{{bad}}}"))]).is_err());
    }
    assert!(
        compile_pack_set(&[doc("p", &BASE.replace("[shoes, null]", "[coat, unknown]"))]).is_err()
    );
    let bytes = doc("p", "").canonical_bytes();
    assert!(!std::str::from_utf8(&bytes).unwrap().contains("enums"));
}

#[test]
fn migrations_can_match_removed_members_but_not_write_them() {
    use meanwhile_compiler::evolution::compile_migration;
    let before = compile_pack_set(&[doc(
        "p",
        &BASE.replace("pending, done", "pending, done, paused"),
    )])
    .unwrap();
    let target = format!(
        "{BASE}
migrations:
  - id: resume
    from: 1
    to: 2
    steps:
      - op: transform_component
        component: Item
        fields:
          slot: old.slot
          other: old.other
          status: \"choose(old.status == 'paused', 'pending', old.status)\""
    );
    let check = |text: &str| {
        let mut new = doc("p", text);
        new.pack.version = 2;
        let after = compile_pack_set(std::slice::from_ref(&new)).unwrap();
        compile_migration(&new, &new.migrations[0], &before, &after)
    };
    check(&target).unwrap();
    assert!(check(&target.replace("'paused'", "'typo'")).is_err());
    assert!(check(&target.replace("'pending'", "'paused'")).is_err());
}

#[test]
fn literal_domains_are_checked_without_coercing_strings_or_other_enums() {
    let source = format!("{BASE}
predicates:
  valid: {{params: {{s: Status}}, expr: \"s == 'pending'\"}}
actions:
  Assign:
    required_perm: write
    params: {{item: 'ref(node)', s: Status, t: str, values: 'list(Status)', slot: Slot}}
    guards: [\"valid('pending') and contains(values, 'done') and 'pending' == s\", \"starts_with(t, 'a') and t < 'z'\"]
    body:
      - op: set_field
        target: item
        component: Item
        field: status
        value: \"choose(true, 'pending', 'done')\"");
    compile_pack_set(&[doc("p", &source)]).unwrap();
    for (from, to) in [
        ("'pending' == s", "'typo' == s"),
        ("'pending' == s", "slot == s"),
        ("valid('pending')", "valid('typo')"),
        ("contains(values, 'done')", "contains(values, 'typo')"),
        ("choose(true, 'pending', 'done')", "slot"),
        ("choose(true, 'pending', 'done')", "t"),
        ("choose(true, 'pending', 'done')", "'pen' + 'ding'"),
        ("choose(true, 'pending', 'done')", "str(s)"),
        ("'pending' == s", "s + '' == t"),
        ("'pending', 'done'", "'pending', 'typo'"),
    ] {
        assert!(
            compile_pack_set(&[doc("p", &source.replace(from, to))]).is_err(),
            "{to}"
        );
    }
}
