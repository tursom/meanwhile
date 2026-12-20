use meanwhile_blueprint::{mw::parse, BlueprintDoc, ExprOp};
use meanwhile_compiler::{compile_mw, compile_pack_set};
use meanwhile_model::Value;

const RULES: &str = r#"pack demo.orders @1
enum State { pending, done }
enum Other { done }
component Order on node { state: State, label: str }
event Changed(state: State)
fn pass(value: State) -> State { return value }
fn next(flag: bool) -> State { return match { flag => .pending, _ => .done } }
fn maybe(flag: bool) -> State? { return match { flag => .done, _ => null } }
fn ready(value: State?) -> bool { return value == .done }
action Advance(order: node, states: [State], flag: bool) requires write {
    guard .pending == order:Order.state and order:Order.state != .done
    guard pass(.done) == .done and contains(states, .pending)
    guard ready(maybe(flag)) or ready(null)
    guard coalesce(maybe(flag), .pending) == State.pending
    let previous = State.pending
    check previous == "pending" and "done" == State.done
    patch order:Order { state: .pending, label: "pending" }
    set order:Order.state = match order:Order.state {
        .pending => .done, State.done => "pending"
    }
    set order:Order.state = match { flag => .done, not flag => "pending", _ => .pending }
    emit Changed { state: .done }
}
on Changed when event.state == .done {}
view Details() { project { state: State.done, label: str(State.pending) } }
"#;

#[test]
fn symbols_bind_in_both_directions_and_specialize_field_comparisons() {
    let doc = parse(RULES).unwrap();
    let plan = compile_mw(&[doc]).unwrap();
    assert!(plan.expr_plans.iter().any(|plan| plan
        .ops
        .iter()
        .any(|op| matches!(op, ExprOp::EnumLiteral(_, _, _, member) if member == "pending"))));
    for symbol in [".done", "State.done", "demo.orders::State.done", "\"done\""] {
        let src = format!(
            "pack demo.orders @1 enum State {{ done }}
            event Changed(state: State)
            action Run() requires write {{ emit Changed {{ state: {symbol} }} }}"
        );
        let plan = compile_mw(&[parse(&src).unwrap()]).unwrap();
        assert!(matches!(
            plan.expr_plans[0].ops.as_slice(),
            [ExprOp::LoadConst(_, Value::Str(value)), ExprOp::Return(_)] if value == "done"
        ));
    }
}

#[test]
fn member_action_shorthand_is_typed_at_the_call_site() {
    let source = "pack p @1
        enum State { done }
        enum Other { done }
        component Job on node { state: State }
        action Change(value: State) on Job requires write { set self:Job.state = value }
        action Run(job: node) requires write { call job:Job.Change(.done) }";
    compile_mw(&[parse(source).unwrap()]).unwrap();
    let wrong = source.replace("value: State", "value: Other");
    assert!(compile_mw(&[parse(&wrong).unwrap()]).is_err());
}

#[test]
fn symbols_require_a_consistent_nominal_domain() {
    for (from, to) in [
        ("pass(.done)", "pass(.missing)"),
        ("pass(.done)", "pass(Other.done)"),
        ("pass(.done) == .done", "pass(.done) == Other.done"),
        (
            ".pending == order:Order.state",
            ".missing == order:Order.state",
        ),
        (
            ".pending == order:Order.state",
            ".pending == order:Order.label",
        ),
        (".pending == order:Order.state", ".pending == .pending"),
        (".pending == order:Order.state", ".pending == null"),
        (".pending == order:Order.state", ".pending == \"pending\""),
        ("contains(states, .pending)", "contains(states, .unknown)"),
        (
            "contains(states, .pending)",
            "contains(\"pending\", .pending)",
        ),
        ("label: \"pending\"", "label: .pending"),
        ("label: \"pending\"", "label: State.pending"),
        (
            "label: \"pending\"",
            "label: match { flag => .done, _ => \"pending\" }",
        ),
        ("state: .pending", "state: Other.done"),
        (
            "emit Changed { state: .done",
            "emit Changed { state: .missing",
        ),
        ("let previous = State.pending", "let previous = .pending"),
        ("state: State.done", "state: .done"),
        ("str(State.pending)", "str(.pending)"),
        (
            "flag => .pending, _ => .done",
            "flag => .pending, _ => .missing",
        ),
        ("fn next(flag: bool) -> State", "fn next(flag: bool) -> str"),
        ("not flag => \"pending\"", "not flag => \"missing\""),
        ("flag => .done, _ => null", "flag => .missing, _ => null"),
    ] {
        assert!(RULES.contains(from));
        let doc = parse(&RULES.replace(from, to)).unwrap();
        assert!(compile_mw(&[doc]).is_err(), "accepted {to}");
    }
}

#[test]
fn patterns_share_coverage_with_quoted_members_but_not_other_types() {
    let source = r#"pack p @1
enum State { pending, active, done }
enum Other { done }
fn rank(s: State) -> int {
    return match s { .pending | State.active => 1, "done" => 2 }
}"#;
    compile_mw(&[parse(source).unwrap()]).unwrap();
    for (from, to) in [
        ("enum State", "open enum State"),
        ("\"done\"", "Other.done"),
        ("\"done\"", ".missing"),
        ("\"done\"", "\"pending\""),
        ("\"done\"", "State.pending"),
        (" | State.active", ""),
        ("s: State", "s: str"),
    ] {
        let doc = parse(&source.replace(from, to)).unwrap();
        assert!(compile_mw(&[doc]).is_err(), "accepted {to}");
    }
}

#[test]
fn explicit_names_resolve_in_the_declaring_pack_and_its_dependencies_only() {
    let base = "pack demo.base @1 enum State { done } fn saved() -> State { return State.done }";
    let check = |src: &str| compile_mw(&[parse(base).unwrap(), parse(src).unwrap()]);
    let source = "pack app @1 use demo.base @1 enum State { pending }
        fn checkState() -> bool { return demo.base::saved() == demo.base::State.done }";
    check(source).unwrap();
    check(&source.replace("demo.base::State.done", ".done")).unwrap();
    check(&source.replace(
        "demo.base::saved() == demo.base::State.done",
        "match demo.base::saved() { demo.base::State.done => true }",
    ))
    .unwrap();
    for edit in [
        source.replace("demo.base::State.done", "State.pending"),
        source.replace("demo.base::State.done", "demo.base::State.pending"),
        source
            .replace("enum State { pending }", "")
            .replace("demo.base::State.done", "State.done"),
        source
            .replace("use demo.base @1", "")
            .replace("demo.base::saved()", ".done"),
    ] {
        assert!(check(&edit).is_err(), "{edit}");
    }
}

#[test]
fn qualified_symbols_see_merged_members_through_transitive_dependencies() {
    let docs = [
        "pack demo.base @1 open enum State { pending }",
        "pack addon @1 use demo.base @1 extend enum demo.base::State { done }",
        "pack app @1 use addon @1 fn done() -> bool { return demo.base::State.done == .done }",
    ];
    compile_mw(&docs.map(|src| parse(src).unwrap())).unwrap();
}

#[test]
fn migration_patterns_use_source_members_but_results_use_target_members() {
    use meanwhile_compiler::evolution::compile_migration;

    let schema = "format: meanwhile.blueprint/2
pack: {id: p, version: 1}
enums: {State: {values: [retired, done]}}
components: {Item: {target: node, fields: {state: {type: State}}}}";
    let before = compile_pack_set(&[BlueprintDoc::from_yaml(schema).unwrap()]).unwrap();
    let target = schema
        .replace("version: 1", "version: 2")
        .replace("retired, ", "");
    let check = |pattern: &str, output: &str| {
        let doc = BlueprintDoc::from_yaml(&format!(r#"{target}
migrations:
  - id: update
    from: 1
    to: 2
    steps:
      - op: transform_component
        component: Item
        fields:
          state: '__mw_match(old.state, __mw_case(__mw_enum("State", "{pattern}")), __mw_enum("", "{output}"), __mw_case("done"), __mw_enum("", "done"))'"#)).unwrap();
        let after =
            compile_pack_set(std::slice::from_ref(&doc)).map_err(|mut errors| errors.remove(0))?;
        compile_migration(&doc, &doc.migrations[0], &before, &after)
    };
    check("retired", "done").unwrap();
    assert!(check("missing", "done").is_err());
    assert!(check("retired", "retired").is_err());
}

#[test]
fn reserved_encoding_requires_two_literal_arguments() {
    let mut doc = BlueprintDoc::from_yaml(
        "format: meanwhile.blueprint/2\npack: {id: p, version: 1}\nenums: {State: {values: [done]}}\npredicates: {test: {params: {s: State}, expr: 'true'}}",
    )
    .unwrap();
    for args in [
        "",
        "'State'",
        "'State', s",
        "s, 'done'",
        "'', ''",
        "'State', 'done', 1",
    ] {
        doc.predicates.get_mut("test").unwrap().expr = format!("s == __mw_enum({args})");
        assert!(
            compile_pack_set(std::slice::from_ref(&doc)).is_err(),
            "{args}"
        );
    }
}
