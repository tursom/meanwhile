use super::*;

#[test]
fn component_dependencies_match_in_preview_and_commit_in_either_name_order() {
    for (base, child) in [("ZBase", "AChild"), ("ABase", "ZChild")] {
        let c = Case::new(&[&format!(
            "format: meanwhile.blueprint/2
pack: {{ id: deps, version: 1 }}
components:
  {base}: {{ target: node }}
  {child}: {{ target: node, requires: [{base}] }}
actions:
  Attach:
    params: {{ parent: 'ref(node)', item: 'ref(node)' }}
    required_perm: write
    body:
      - {{ op: patch, target: parent, component: {base}, fields: {{}} }}
      - {{ op: patch, target: item, component: {child}, fields: {{}} }}"
        )]);
        c.seed(vec![c.put("a", []), c.put("b", [])]);
        let attach = |parent| {
            c.batch(
                "attach",
                vec![call(
                    "deps.Attach",
                    [("parent", node(parent)), ("item", node("a"))],
                )],
            )
        };
        let before = c.snapshot().scope_root_hash(&scope()).unwrap();
        let assert_unchanged = || {
            assert_eq!(c.snapshot().revision(), Revision(1));
            assert_eq!(c.snapshot().scope_root_hash(&scope()).unwrap(), before);
            assert!(c.store.get_receipt("attach").unwrap().is_none());
        };
        // Installing the prerequisite on a different node cannot satisfy it.
        for preview in [true, false] {
            let mut req = attach("b");
            req.batch.preview = preview;
            let err = c.rt.apply(&c.store, &c.packs, req).unwrap_err();
            assert_eq!(err.code, ErrorCode::SchemaInvalid);
            assert_eq!(err.message, "missing required component");
            assert_unchanged();
        }

        let mut req = attach("a");
        req.batch.preview = true;
        assert!(matches!(
            c.apply(req.clone()),
            ApplyOutcome::Committed {
                revision: Revision(1),
                ..
            }
        ));
        assert_unchanged();
        req.batch.preview = false;
        assert!(matches!(
            c.apply(req),
            ApplyOutcome::Committed {
                revision: Revision(2),
                replayed: false,
                ..
            }
        ));
        let c = reopen(c);
        let a = c
            .snapshot()
            .read_node(&scope(), &NodeId("a".into()))
            .unwrap()
            .unwrap();
        assert_eq!(a.components.len(), 2);
        for name in [base, child] {
            assert_eq!(a.components[&c.id(&format!("deps.{name}"))], map([]));
        }
    }
}
