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
fn analyzers_control_recall_but_store_the_same_document() {
    let c = Case::new(&[DOC]);
    c.seed(vec![c.put("a", [])]);
    let body = "Alphabet 中文词典";
    write(&c, "init", true, body);
    let c = reopen(c);
    let search = |view, q| c.data(query(view, [("q", text(q))]));
    assert_eq!(search("idx.Exact", "ALPHABET"), hit());
    assert_eq!(search("idx.Exact", "alphabex"), List(vec![]));
    assert_eq!(search("idx.Exact", "中文词典"), List(vec![]));
    assert_eq!(search("idx.Fuzzy", "alphabex"), hit());
    assert_eq!(search("idx.Fuzzy", "中文词典"), List(vec![]));
    assert_eq!(search("idx.Cjk", "典"), hit());
    assert_eq!(search("idx.Cjk", "中文"), hit());
    assert_eq!(search("idx.Cjk", "alphabet"), List(vec![]));
    {
        let snapshot = c.snapshot();
        for name in ["idx.exact", "idx.fuzzy", "idx.cjk"] {
            assert_eq!(
                snapshot.read_search_documents(&scope(), name).unwrap(),
                [(node_ref("a"), body.to_owned())]
            );
        }
    }
    write(&c, "replace", true, "中文");
    let c = reopen(c);
    assert_eq!(
        c.data(query("idx.Exact", [("q", text("alphabet"))])),
        List(vec![])
    );
    assert_eq!(
        c.snapshot()
            .read_search_documents(&scope(), "idx.exact")
            .unwrap(),
        [(node_ref("a"), "中文".to_owned())]
    );
}

#[test]
fn text_search_after_reopen_uses_the_requested_revision() {
    let c = Case::new(&[DOC]);
    c.seed(vec![c.put("a", [])]);
    write(
        &c,
        "notice",
        true,
        "南京长江大桥夜间检修，请改乘地铁。Bridge closed overnight.",
    );
    let notice = c.snapshot().revision();
    write(&c, "update", true, "轮渡恢复运营。Ferry service resumed.");
    let c = reopen(c);
    for (view, old, current) in [
        ("idx.Cjk", "长江大桥", "轮渡"),
        ("idx.Exact", "bridge", "ferry"),
    ] {
        let search = |at, q| {
            let mut request = query(view, [("q", text(q))]);
            request.at = at;
            c.data(request)
        };
        assert_eq!(search(None, old), List(vec![]));
        assert_eq!(search(None, current), hit());
        assert_eq!(search(Some(notice), old), hit());
        assert_eq!(search(Some(notice), current), List(vec![]));
    }
}
