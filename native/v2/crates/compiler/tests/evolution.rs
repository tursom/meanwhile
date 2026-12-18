#![forbid(unsafe_code)]

use meanwhile_blueprint::*;
use meanwhile_compiler::{compile_inherited, compile_pack_set, evolution::*};
use meanwhile_model::{CompTypeId, ErrorCode, Value};

const OLD: &str = r#"format: meanwhile.blueprint/2
pack: {id: demo.cooking, version: 1}
components:
  Food: {target: node, fields: {mass_kg: {type: int}, label: {type: str}}}
"#;

const NEW: &str = r#"format: meanwhile.blueprint/2
pack: {id: demo.cooking, version: 2}
components:
  Food:
    target: node
    fields:
      name: {type: str}
      mass_g: {type: int, min: 0}
      made_at: {type: int, min: 0}
      preserved: {type: bool, default: false}
migrations:
  - id: food_v1_to_v2
    from: 1
    to: 2
    params:
      legacy_made_at: {type: int, min: 0}
      cold: {type: bool, default: false}
    steps:
      - op: transform_component
        component: Food
        fields:
          name: old.label
          mass_g: old.mass_kg * 1000
          made_at: params.legacy_made_at
          preserved: 'false'
    assertions:
      - {component: Food, expr: 'new.mass_g >= 0'}
"#;

const ADD: &str = r#"format: meanwhile.blueprint/2
pack: {id: demo.freshness, version: 1}
requires: [{id: demo.cooking, version: 2}]
components:
  Storage:
    target: node
    fields:
      temperature_c: {type: int}
      active: {type: bool, default: true}
installation:
  params:
    temperature_c: {type: int, min: -40, max: 50}
  steps:
    - op: attach_component
      target: node
      select: 'has(self, demo.cooking.Food) and not has(self, Storage)'
      component: Storage
      fields:
        temperature_c: params.temperature_c
"#;

fn parse(source: &str) -> BlueprintDoc {
    BlueprintDoc::from_yaml(source).unwrap()
}

#[test]
fn evolution_syntax_is_normalized_but_unbound_old_fields_are_not_interchangeable() {
    let digest = |food: &str, storage: &str| {
        compile_pack_set(&[parse(food), parse(storage)])
            .unwrap()
            .pack_digest
    };
    let formatted = NEW
        .replace("old.mass_kg * 1000", "(old.mass_kg)*((1000))")
        .replace("new.mass_g >= 0", "(new.mass_g>=0)");
    let add = ADD
        .replace("has(self, Storage)", "(has(self,Storage))")
        .replace(
            "temperature_c: params.temperature_c",
            "temperature_c: (params.temperature_c)",
        );
    let original = digest(NEW, ADD);
    assert_eq!(original, digest(&formatted, &add));
    // A target-only compilation uses the same placeholder slot for all old.*.
    assert_ne!(
        original,
        digest(&NEW.replace("old.label", "old.title"), ADD)
    );
    assert_ne!(
        original,
        digest(NEW, &ADD.replace("and not has", "and has"))
    );
}

#[test]
fn plans_use_sorted_row_and_parameter_slots_and_locked_selector_ids() {
    let before = compile_pack_set(&[parse(OLD)]).unwrap();
    let docs = [parse(ADD), parse(NEW)];
    let after = compile_inherited(&docs, &before.comp_by_name).unwrap();
    let plan = compile_migration(&docs[1], &docs[1].migrations[0], &before, &after).unwrap();
    assert_eq!(plan.steps[0].component, CompTypeId(128));
    let f = &plan.steps[0].fields;
    use ExprOp::*;
    use SlotRef::*;
    assert!(matches!(f["name"].ops[0], LoadSlot(_, EventField(0))));
    assert!(matches!(
        f["mass_g"].ops.as_slice(),
        [
            LoadSlot(_, EventField(1)),
            LoadConst(_, Value::Int(1000)),
            Mul(..),
            Return(_)
        ]
    ));
    assert!(matches!(f["made_at"].ops[0], LoadSlot(_, Param(1))));
    assert!(matches!(
        f["preserved"].ops[0],
        LoadConst(_, Value::Bool(false))
    ));
    assert!(matches!(
        plan.assertions[0].expr.ops.as_slice(),
        [
            LoadSlot(_, EventField(1)),
            LoadConst(_, Value::Int(0)),
            Ge(..),
            Return(_)
        ]
    ));

    let plan =
        compile_installation(&docs[0], docs[0].installation.as_ref().unwrap(), &after).unwrap();
    let step = &plan.steps[0];
    assert_eq!(step.component, CompTypeId(129));
    assert_eq!(step.target, TargetKind::Node);
    assert!(matches!(
        step.select.ops.as_slice(),
        [
            LoadSlot(_, SelfEntity),
            HasComp(_, _, CompTypeId(128)),
            JumpIfFalse(..),
            LoadSlot(_, SelfEntity),
            HasComp(_, _, CompTypeId(129)),
            Not(..),
            Return(_)
        ]
    ));
    assert!(matches!(
        step.fields["temperature_c"].ops[0],
        LoadSlot(_, Param(0))
    ));
    assert!(!step.fields.contains_key("active"));
}

#[test]
fn execution_only_accepts_steps_in_the_declared_document() {
    let before = compile_pack_set(&[parse(OLD)]).unwrap();
    let docs = [parse(NEW), parse(ADD)];
    let after = compile_inherited(&docs, &before.comp_by_name).unwrap();
    let changed = parse(&NEW.replace("1000", "100"));
    assert!(compile_migration(&docs[0], &changed.migrations[0], &before, &after).is_err());
    let changed = parse(&ADD.replace("params.temperature_c", "'0'"));
    assert!(
        compile_installation(&docs[1], changed.installation.as_ref().unwrap(), &after).is_err()
    );
}

#[test]
fn source_binding_checks_coverage_types_and_identity_before_any_scan() {
    for (old, new) in [
        (OLD.to_owned(), NEW.replace("old.label", "old.unknown")),
        (OLD.to_owned(), NEW.replace("old.label", "\"'fixed'\"")),
        (OLD.replace("type: str", "type: int"), NEW.to_owned()),
        (OLD.replace("type: int", "type: str"), NEW.to_owned()),
        (OLD.replace("target: node", "target: edge"), NEW.to_owned()),
        (OLD.replace("version: 1", "version: 2"), NEW.to_owned()),
        (OLD.replace("Food:", "Other:"), NEW.to_owned()),
    ] {
        // Keep the same numeric ID even for a changed target or name.
        let source = parse(&old);
        let name = source.components.keys().next().unwrap();
        let layout = [(format!("demo.cooking.{name}"), CompTypeId(128))].into();
        let before = compile_inherited(&[source], &layout).unwrap();
        let doc = parse(&new);
        let after = compile_pack_set(std::slice::from_ref(&doc)).unwrap();
        let error = compile_migration(&doc, &doc.migrations[0], &before, &after).unwrap_err();
        assert!(error.span.unwrap().rule.starts_with("migrations.0"));
    }
}

#[test]
fn target_compilation_rejects_invalid_paths_and_unsafe_or_mistyped_expressions() {
    for (old, bad) in [
        ("from: 1", "from: 2"),
        ("from: 1", "from: 3"),
        ("to: 2", "to: 3"),
        ("from: 1", "from: 1\n    from_doc_id: bogus"),
        ("component: Food", "component: foreign.Food"),
        (
            "legacy_made_at: {type: int, min: 0}",
            "legacy_made_at: {type: int, min: 0, default: -1}",
        ),
        ("old.label", "new.name"),
        ("old.label", "get(node, Food.name)"),
        ("old.label", "choose(true, old.label, callback())"),
        ("old.label", "old.a.b"),
        ("old.mass_kg * 1000", "acc"),
        ("old.mass_kg * 1000", "random(1, 9)"),
        ("params.legacy_made_at", "params.missing"),
        ("params.legacy_made_at", "params.cold"),
        ("preserved: 'false'", ""),
        (
            "preserved: 'false'",
            "preserved: 'false'\n          extra: 'true'",
        ),
        ("new.mass_g >= 0", "old.mass_kg >= 0"),
        ("new.mass_g >= 0", "new.mass_g"),
        ("new.mass_g >= 0", "new.missing == null"),
    ] {
        let doc = parse(&NEW.replace(old, bad));
        let err = compile_pack_set(&[doc]).unwrap_err().remove(0);
        assert!(err.span.unwrap().rule.starts_with("migrations.0"), "{bad}");
    }
}

#[test]
fn duplicate_writes_and_undeclared_dependency_reads_are_blocked() {
    let mut doc = parse(NEW);
    doc.migrations.push(doc.migrations[0].clone());
    assert!(compile_pack_set(std::slice::from_ref(&doc)).is_err());
    doc.migrations.pop();
    let steps = &mut doc.migrations[0].steps;
    steps.push(steps[0].clone());
    assert!(compile_pack_set(&[doc]).is_err());

    for (old, bad) in [
        ("requires: [{id: demo.cooking, version: 2}]", ""),
        ("component: Storage", "component: demo.cooking.Food"),
        ("has(self, Storage)", "has(edge, Storage)"),
        ("has(self, Storage)", "get(self, Storage.active)"),
        ("has(self, Storage)", "has(self, Unknown)"),
        ("has(self, Storage)", "params.temperature_c"),
        ("target: node\n      select", "target: edge\n      select"),
        ("params.temperature_c", "old.temperature_c"),
        ("params.temperature_c", "has(self, Storage)"),
        ("temperature_c: params.temperature_c", "active: 'true'"),
        ("min: -40", "min: 100"),
        (
            "target: node\n    fields",
            "target: node\n    ephemeral: true\n    fields",
        ),
    ] {
        let err = compile_pack_set(&[parse(NEW), parse(&ADD.replace(old, bad))])
            .unwrap_err()
            .remove(0);
        assert!(err.span.unwrap().rule.starts_with("installation"), "{bad}");
    }
}

#[test]
fn same_version_requires_a_digest_and_evolution_content_affects_the_cache_key() {
    let source = NEW.replace(
        "from: 1",
        &format!("from: 2\n    from_doc_id: sha256:{}", "a".repeat(64)),
    );
    let prior = parse(&OLD.replace("version: 1", "version: 2"));
    let before = compile_pack_set(&[prior]).unwrap();
    let docs = [parse(&source)];
    let after = compile_pack_set(&docs).unwrap();
    compile_migration(&docs[0], &docs[0].migrations[0], &before, &after).unwrap();
    let alternate = compile_pack_set(&[parse(&source.replace("1000", "100"))]).unwrap();
    assert_ne!(after.pack_digest, alternate.pack_digest);
    let deep = format!("{}old.mass_kg{}", "(".repeat(80), ")".repeat(80));
    let err = compile_pack_set(&[parse(&NEW.replace("old.mass_kg", &deep))]).unwrap_err();
    assert_eq!(err[0].code, ErrorCode::BudgetExceeded);
}
