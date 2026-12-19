#![forbid(unsafe_code)]

use meanwhile_blueprint::BlueprintDoc;
use meanwhile_compiler::{compile_inherited, compile_pack_set, PlanCache};
use meanwhile_model::{ErrorCode, Hash32};
use std::sync::Arc;

fn doc(expr: &str) -> BlueprintDoc {
    let mut doc = BlueprintDoc::from_yaml(
        "format: meanwhile.blueprint/2
pack: {id: test, version: 1}
views:
  Read:
    params: {x: int, y: int, z: int}
    body:
      - op: project
        fields: {answer: x}",
    )
    .unwrap();
    let meanwhile_blueprint::QueryStmt::Project { fields, .. } =
        &mut doc.views.get_mut("Read").unwrap().body[0]
    else {
        unreachable!()
    };
    fields.insert("answer".into(), expr.into());
    doc
}

fn digest(expr: &str) -> Hash32 {
    compile_pack_set(&[doc(expr)]).unwrap().pack_digest
}

#[test]
fn grouping_and_delimiters_do_not_replace_syntax_or_literal_content() {
    for (a, b) in [
        ("x + y*z", " ( (x) + \n ( y * (z) ) ) "),
        ("x-y-z", "((x-y)-z)"),
        ("-x + 1", "(-(x))+001"),
        ("0.125", "125E-3"),
        ("not x < y and y < z", "(not (x<y)) and (y<z)"),
        (
            r#"choose(x>0,'a\nb', '()')"#,
            "choose((x > 0), \"a\nb\", (\"()\"))",
        ),
    ] {
        assert_eq!(digest(a), digest(b), "{a} / {b}");
    }
    for (a, b) in [
        ("x-y-z", "x-(y-z)"),
        ("(x+y)*z", "x+y*z"),
        ("x+y", "y+x"),
        ("-x", "x"),
        ("1", "1.0"),
        ("1.0", "1.0000000000000002"),
        ("'x'", "x"),
        ("'a b'", "'ab'"),
        ("'a\\nb'", "'a\\\\nb'"),
        ("x==y", "x!=y"),
        ("x<y and y<z", "x<y or y<z"),
        ("min_non_null(x,y)", "max_non_null(x,y)"),
        ("coalesce(coalesce(x),y)", "coalesce(coalesce(x,y))"),
    ] {
        assert_ne!(digest(a), digest(b), "{a} / {b}");
    }
}

#[test]
fn normalization_accepts_literals_at_the_validated_depth_limit() {
    for literal in ["-9223372036854775808", "decimal('1')", "rational('1/2')"] {
        let nested = format!("{}{literal}{}", "(".repeat(64), ")".repeat(64));
        assert_eq!(digest(&nested), digest(literal));
    }
}

#[test]
fn cache_reuses_validated_equivalents_but_not_invalid_input() {
    let cache = PlanCache::new(1);
    let a = doc("x + 1");
    let b = doc("((x)+1)");
    assert_ne!(a.canonical_bytes(), b.canonical_bytes());
    let plan = cache.get_or_compile(&[a]).unwrap();
    let other = cache.get_or_compile(std::slice::from_ref(&b)).unwrap();
    assert!(Arc::ptr_eq(&plan, &other));
    let excessive = format!("{}x+1{}", "(".repeat(90), ")".repeat(90));
    assert_eq!(
        cache.get_or_compile(&[doc(&excessive)]).unwrap_err()[0].code,
        ErrorCode::BudgetExceeded
    );
    assert!(cache.get_or_compile(&[doc("(x+1")]).is_err());
    assert!(Arc::ptr_eq(&other, &cache.get_or_compile(&[b]).unwrap()));
}

#[test]
fn graph_filters_nested_actions_and_non_expression_data() {
    let base = r#"format: meanwhile.blueprint/2
pack: {id: test, version: 1}
components:
  Note: {target: node, fields: {text: {type: str, default: 'a b'}}}
  Path: {target: edge, edge_index: true}
indexes:
  named: {target: Note, where: 'len(text) > 0', order_by: [text, entity_id]}
actions:
  Mark:
    params: {root: 'ref(node)'}
    required_perm: write
    guards: ['has(root, Note)']
    body:
      - op: for_each
        seed: root
        limit: 2
        graph:
          op: neighbors
          direction: outgoing
          edge_filter: {primary_comp: Path}
          edge_guard: 'has(edge, Path)'
          node_filter: 'has(node, Note)'
          limit: 3
        body:
          - {op: patch, target: node, component: Note, fields: {text: "'mark'"}}
"#;
    let parse = |s: &str| BlueprintDoc::from_yaml(s).unwrap();
    let formatted = base
        .replace("len(text) > 0", "(len((text))>0)")
        .replace("has(root, Note)", "has( root,Note )")
        .replace("has(edge, Path)", "(has(edge,Path))")
        .replace("has(node, Note)", "has(node,Note)")
        .replace("\"'mark'\"", "'\"mark\"'");
    let source = compile_pack_set(&[parse(base)]).unwrap();
    let inherited = |s: &str| {
        compile_inherited(&[parse(s)], &source.comp_by_name)
            .unwrap()
            .pack_digest
    };
    assert_eq!(inherited(base), inherited(&formatted));
    assert_ne!(inherited(base), source.pack_digest);
    for change in [
        base.replace("a b", "ab"),
        base.replace("'mark'", "'marked'"),
        base.replace("len(text) > 0", "len(text) >= 0"),
        base.replace("has(edge, Path)", "not has(edge, Path)"),
        base.replace("required_perm: write", "required_perm: author"),
    ] {
        assert_ne!(inherited(base), inherited(&change));
    }
}
