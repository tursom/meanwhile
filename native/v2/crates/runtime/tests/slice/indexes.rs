use super::*;

const DOC: &str = "format: meanwhile.blueprint/2
pack: { id: idx, version: 1 }
components:
  Data:
    target: node
    fields:
      active: { type: bool }
      body: { type: str }
indexes:
  live: { target: Data, where: 'active and len(body) > 0', order_by: [body, entity_id] }
search_indexes:
  exact: { target: Data, fields: [body], analyzers: [token_bm25] }
  fuzzy: { target: Data, fields: [body], analyzers: [fuzzy_trigram] }
  cjk: { target: Data, fields: [body], analyzers: [cjk_ngram] }
actions:
  Write:
    params: { item: 'ref(node)', body: str, active: bool }
    required_perm: write
    body:
      - { op: patch, target: item, component: Data, fields: { body: body, active: active } }
views:
  Live:
    body:
      - { op: index_range, index: live, limit: 10 }
      - { op: project, fields: { item: node } }
  Exact:
    params: { q: str }
    body:
      - { op: text_search, index: exact, query: q, limit: 10 }
      - { op: project, fields: { item: node } }
  Fuzzy:
    params: { q: str }
    body:
      - { op: text_search, index: fuzzy, query: q, limit: 10 }
      - { op: project, fields: { item: node } }
  Cjk:
    params: { q: str }
    body:
      - { op: text_search, index: cjk, query: q, limit: 10 }
      - { op: project, fields: { item: node } }";

fn write(c: &Case, key: &str, active: bool, body: &str) {
    let command = call(
        "idx.Write",
        [
            ("item", node("a")),
            ("active", Bool(active)),
            ("body", text(body)),
        ],
    );
    assert!(matches!(
        c.apply(c.batch(key, vec![command])),
        ApplyOutcome::Committed { .. }
    ));
}

fn hit() -> Value {
    List(vec![map([("item", node("a"))])])
}

#[test]
fn ordered_filter_removes_and_restores_the_row() {
    let c = Case::new(&[DOC]);
    c.seed(vec![c.put("a", [])]);
    write(&c, "init", true, "alphabet");
    assert_eq!(c.data(query("idx.Live", [])), hit());
    write(&c, "off", false, "alphabet");
    let c = reopen(c);
    assert_eq!(c.data(query("idx.Live", [])), List(vec![]));
    write(&c, "on", true, "alphabet");
    assert_eq!(c.data(query("idx.Live", [])), hit());
}

#[test]
fn analyzers_control_persisted_postings_and_recall() {
    let c = Case::new(&[DOC]);
    c.seed(vec![c.put("a", [])]);
    write(&c, "init", true, "alphabet 中文");
    let c = reopen(c);
    let search = |view, q| c.data(query(view, [("q", text(q))]));
    assert_eq!(search("idx.Exact", "ALPHABET"), hit());
    assert_eq!(search("idx.Exact", "alphabex"), List(vec![]));
    assert_eq!(search("idx.Exact", "中文"), List(vec![]));
    assert_eq!(search("idx.Fuzzy", "alphabex"), hit());
    assert_eq!(search("idx.Cjk", "中文"), hit());
    assert_eq!(search("idx.Cjk", "alphabet"), List(vec![]));
    {
        let snapshot = c.snapshot();
        for (name, term) in [
            ("idx.exact", "w:alphabet"),
            ("idx.fuzzy", "t:alp"),
            ("idx.cjk", "b:中文"),
        ] {
            for other in ["idx.exact", "idx.fuzzy", "idx.cjk"] {
                let rows = snapshot
                    .read_search_postings(&scope(), other, term)
                    .unwrap();
                assert_eq!(rows.len(), usize::from(name == other), "{other} {term}");
            }
        }
    }
    write(&c, "replace", true, "中文");
    let c = reopen(c);
    assert_eq!(
        c.data(query("idx.Exact", [("q", text("alphabet"))])),
        List(vec![])
    );
    assert!(c
        .snapshot()
        .read_search_postings(&scope(), "idx.exact", "dl")
        .unwrap()
        .is_empty());
}
