use super::*;
use crate::compile_pack_set;

fn doc(id: &str, body: &str) -> BlueprintDoc {
    BlueprintDoc::from_yaml(&format!(
        "format: meanwhile.blueprint/2\npack: {{id: {id}, version: 1}}\n{body}"
    ))
    .unwrap()
}

#[test]
fn mw_conditions_inline_forward_calls_with_a_focus_receiver() {
    let source = mw::parse(
        "pack demo @1
         guide {
             focus: {x: node default 'seed'}
             note when ready(x) and x:C.ok(): 'yes'
         }
         fn ready(n:node) -> bool { return n has C }
         fn ok() on C -> bool { return self:C.n > 0 }
         component C on node { n:int }",
    )
    .unwrap();
    let plan = crate::compile_mw(&[source]).unwrap();
    let id = plan.guide.as_ref().unwrap().packs["demo"].notes[0]
        .when
        .unwrap();
    let ops = &plan.expr_plans[id as usize].ops;
    assert!(ops.iter().any(|op| matches!(op, ExprOp::HasComp(..))));
    assert!(ops.iter().any(|op| matches!(op, ExprOp::GetField(..))));
    for op in ops {
        if let ExprOp::LoadSlot(_, slot) = op {
            assert!(matches!(slot, SlotRef::Param(0)));
        }
    }
}

#[test]
fn topology_merges_independent_overrides_before_any_when_is_lowered() {
    let dep = doc(
        "z.dep",
        r#"
enums: {State: {open: true, values: [ready]}}
components: {Item: {target: node, fields: {state: {type: State}}}}
guide:
  focus:
    status: {type: State, default: ready, from_query: List}
    who: {type: 'optional(ref(node))', default: init, from_query: List}
  notes: [{when: 'active', text: abc}, {text: xyz}]
  entry: [Show]
queries:
  List: {body: [], guide: {alias: list, when: 'status == "ready"'}}
views:
  Show:
    params: {target: ref, limit: 'optional(int)'}
    body: []
    guide: {bind: {target: who}, when: 'who != null', hide_empty: true, fields: {v: Value}}
actions:
  Run:
    required_perm: write
    params: {active: int, who: 'ref(node)'}
    guards: ['active > 0']
    body: []
    guide: {alias: list, lens: extra, when: active, confirm: true, when_blocked: wait, after: done}
"#,
    );
    let root = doc(
        "a.root",
        r#"
requires: [{id: z.dep, version: 1}]
extend_enums: {z.dep.State: {values: [done]}}
guide:
  focus:
    active: {type: bool}
    status: {type: z.dep.State, default: done}
    who: {type: 'optional(ref(node))', from_query: Find}
  components: {z.dep.Item: {label: Item, fields: {state: State}}}
  lenses: {extra: {when: 'status == "done"', views: [z.dep.Show, Find]}}
queries:
  Find: {params: {status: z.dep.State}, body: []}
"#,
    );
    for docs in [[root.clone(), dep.clone()], [dep, root]] {
        let plan = compile_pack_set(&docs).unwrap();
        let g = plan.guide.as_ref().unwrap();
        assert_eq!(g.focus_order, ["active", "status", "who"]);
        assert_eq!(g.focus["status"].ty, "z.dep.State");
        assert_eq!(g.focus["status"].default.as_ref().unwrap(), "done");
        assert_eq!(g.focus["status"].from_query.as_deref(), Some("z.dep.List"));
        assert_eq!(g.focus["who"].default.as_ref().unwrap(), "init");
        assert_eq!(g.focus["who"].from_query.as_deref(), Some("a.root.Find"));
        let dep = &g.packs["z.dep"];
        assert_eq!(dep.focus["status"].default.as_ref().unwrap(), "ready");
        assert_eq!(dep.entry, ["z.dep.Show"]);
        assert_eq!(dep.notes[1].text, "xyz");
        assert!(dep.notes[1].when.is_none());
        let lens = &g.packs["a.root"].lenses["extra"];
        assert_eq!(lens.views, ["z.dep.Show", "a.root.Find"]);
        assert_eq!(g.action_aliases["list"], "z.dep.Run");
        assert_eq!(g.query_aliases["list"], "z.dep.List");
        let action = plan.actions["z.dep.Run"].guide.as_ref().unwrap();
        assert_eq!(action.confirm, Some(true));
        assert_eq!(action.when_blocked.as_deref(), Some("wait"));
        assert_eq!(action.after.as_deref(), Some("done"));
        assert_eq!(action.bind["who"], "who");
        assert!(!action.bind.contains_key("active"));
        let view = plan.views["z.dep.Show"].guide.as_ref().unwrap();
        assert!(view.hide_empty);
        assert_eq!(view.bind["target"], "who");
        assert_eq!(view.fields["v"], "Value");
        assert_eq!(
            plan.queries["a.root.Find"].guide.as_ref().unwrap().bind["status"],
            "status"
        );
        let query = plan.queries["z.dep.List"].guide.as_ref().unwrap();
        for (id, slot, rule) in [
            (dep.notes[0].when, 0, "guide.notes.0.when"),
            (lens.when, 1, "guide.lenses.extra.when"),
            (action.when, 0, "actions.Run.guide.when"),
            (query.when, 1, "queries.List.guide.when"),
            (view.when, 2, "views.Show.guide.when"),
        ] {
            let id = id.unwrap();
            assert_eq!(plan.source_map[&id].rule, rule);
            assert!(matches!(plan.expr_plans[id as usize].ops[0],
                ExprOp::LoadSlot(_, SlotRef::Param(i)) if i == slot));
        }
    }
}

#[test]
fn focus_conflicts_use_nominal_enum_identity_and_reference_kind() {
    for (a, b) in [
        ("State", "State"),
        ("ref(node)", "ref(edge)"),
        ("int", "float"),
    ] {
        let src = |ty: &str| {
            format!("enums: {{State: {{values: [v]}}}}\nguide: {{focus: {{x: {{type: '{ty}'}}}}}}")
        };
        let dep = doc("dep", &src(a));
        let root = doc(
            "root",
            &format!("requires: [{{id: dep, version: 1}}]\n{}", src(b)),
        );
        let err = compile_pack_set(&[root, dep]).unwrap_err().remove(0);
        assert_eq!(err.code, ErrorCode::CompileError);
        assert_eq!(err.span.unwrap().pack_id, "root");
    }
}

#[test]
fn focus_defaults_and_types_are_checked_even_when_unused() {
    for spec in [
        "type: State, default: bad",
        "type: 'optional(State)', default: bad",
        "type: Missing",
        "type: other.Missing",
        "type: 'list(int)'",
        "type: 'ref(edge)', default: 1",
        "type: int, default: null",
        "type: bool, default: 1",
        "type: int, default: '1'",
    ] {
        let src =
            format!("enums: {{State: {{values: [ok]}}}}\nguide: {{focus: {{x: {{{spec}}}}}}}");
        compile_pack_set(&[doc("p", &src)]).expect_err(spec);
    }
    for key in ["self", "node", "acc", "match", "__mw_slot", "bad.name"] {
        let src = format!("guide: {{focus: {{{key}: {{type: int}}}}}}");
        compile_pack_set(&[doc("p", &src)]).expect_err(key);
    }
}

#[test]
fn when_rejects_non_bool_and_implicit_slots_even_inside_inlined_functions() {
    for expr in [
        "arg",
        "flag",
        "1",
        "acc == 0",
        "edge != null",
        "self != null",
        "hidden()",
    ] {
        let src = format!(
            r#"
guide: {{focus: {{flag: {{type: 'optional(bool)'}}}}}}
predicates: {{hidden: {{expr: 'node != null'}}}}
actions:
  A: {{params: {{arg: bool}}, required_perm: write, body: [], guide: {{when: '{expr}'}}}}
"#
        );
        let err = compile_pack_set(&[doc("p", &src)])
            .expect_err(expr)
            .remove(0);
        assert_eq!(err.code, ErrorCode::CompileError);
        assert_eq!(err.span.unwrap().rule, "actions.A.guide.when");
    }
    let src = r#"
components: {C: {target: node}}
capabilities: {present: {expr: 'has(self, C)'}}
guide: {focus: {guide: {type: 'ref(node)'}}, notes: [{when: 'present(guide)', text: ok}]}
"#;
    compile_pack_set(&[doc("p", src)]).unwrap();
}

#[test]
fn bindings_do_not_narrow_references_or_coerce_enums_and_numbers() {
    for (param, target) in [
        ("ref(node)", "r"),
        ("ref(edge)", "n"),
        ("str", "s"),
        ("State", "text"),
        ("float", "i"),
        ("int", "missing"),
    ] {
        let src = format!(
            r#"
enums: {{State: {{values: [v]}}}}
guide:
  focus: {{r: {{type: ref}}, n: {{type: 'ref(node)'}}, s: {{type: State}}, text: {{type: str}}, i: {{type: int}}}}
queries:
  Q: {{params: {{x: '{param}'}}, body: [], guide: {{bind: {{x: {target}}}}}}}
"#
        );
        let err = compile_pack_set(&[doc("p", &src)])
            .expect_err(param)
            .remove(0);
        assert_eq!(err.span.unwrap().rule, "queries.Q.guide.bind");
    }
}

#[test]
fn references_require_visible_declarations_and_satisfiable_parameters() {
    let other = doc(
        "other",
        "queries: {Q: {body: []}}\nenums: {State: {values: [v]}}",
    );
    for body in [
        "guide: {entry: [other.Q]}",
        "guide: {focus: {x: {type: other.State}}}",
        "guide: {entry: [Unknown]}",
        "guide: {entry: [Need]}",
        "guide: {lenses: {l: {views: [Need]}}}",
        "guide: {focus: {x: {type: int, from_query: Need}}}",
        "guide: {focus: {x: {type: int, from_query: Unknown}}}",
        "guide: {focus: {x: {type: int, from_query: Self}}}",
        "guide: {focus: {x: {type: int, from_query: Bound}}}\nqueries: {Bound: {params: {b: int}, body: [], guide: {bind: {b: x}}}}",
        "actions: {A: {required_perm: write, body: [], guide: {lens: missing}}}",
        "actions: {A: {required_perm: write, body: [], guide: {bind: {absent: x}}}}",
    ] {
        let views = "views:\n  Need: {params: {required: int}, body: []}\n  Self: {params: {x: int}, body: []}";
        let src = format!("{body}\n{views}");
        compile_pack_set(&[doc("p", &src), other.clone()]).expect_err(body);
    }
}

#[test]
fn alias_namespaces_are_global_case_sensitive_and_count_characters() {
    let first = doc(
        "first",
        r#"
actions: {A: {required_perm: write, body: [], guide: {alias: go}}}
views: {V: {body: [], guide: {alias: go}}}
"#,
    );
    for alias in [
        "go",
        "first.A",
        "second.B",
        "",
        "-bad",
        ".bad",
        "a/b",
        "é",
        &"字".repeat(65),
    ] {
        let src = format!(
            "actions: {{B: {{required_perm: write, body: [], guide: {{alias: '{alias}'}}}}}}"
        );
        compile_pack_set(&[first.clone(), doc("second", &src)]).expect_err(alias);
    }
    for alias in ["go", "first.V"] {
        let src = format!("queries: {{Q: {{body: [], guide: {{alias: {alias}}}}}}}");
        compile_pack_set(&[first.clone(), doc("second", &src)]).expect_err(alias);
    }
    let second = doc("second", "queries: {Q: {body: [], guide: {alias: Go}}}");
    let plan = compile_pack_set(&[second, first]).unwrap();
    let aliases = &plan.guide.as_ref().unwrap().query_aliases;
    assert_eq!(aliases["go"], "first.V");
    assert_eq!(aliases["Go"], "second.Q");
    assert!(valid_alias(&"字".repeat(64)));
    assert!(valid_alias("0_𠀀.〇-9"));
}
