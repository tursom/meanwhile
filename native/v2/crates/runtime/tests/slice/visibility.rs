// Paired worlds for the public query path. The native probes do not use the
// model's permission predicate: all filtering must happen in RedactingView.
use super::*;

const SOURCE: &str =
    include_str!("../../../../../../docs/v2/examples/verification/self/visibility.mw");

fn commit(c: &Case, id: &str, commands: Vec<CommandCall>) {
    let mut req = c.batch(id, commands);
    for cmd in &req.batch.commands {
        req.token
            .scope_grants
            .insert(cmd.scope.clone(), token().scope_grants[&scope()].clone());
    }
    assert!(matches!(
        c.apply(req),
        ApplyOutcome::Committed {
            replayed: false,
            ..
        }
    ));
}

fn world() -> Case {
    let c = Case::from_docs(&[parse_mw(SOURCE)], vec![]);
    commit(&c, "init", vec![call("self.visibility.Initialize", [])]);
    c
}

fn observer() -> AuthorityToken {
    let mut auth = token();
    auth.purpose = Purpose::UserQuery;
    auth.scope_grants.get_mut(&scope()).unwrap().perms = [ActionPerm::Read].into();
    auth
}

fn team_reader() -> AuthorityToken {
    let mut auth = observer();
    auth.scope_grants.get_mut(&scope()).unwrap().allowed_tags =
        Some([("team".into(), ["blue".into()].into())].into());
    auth
}

#[derive(Debug, PartialEq)]
struct Page {
    data: Value,
    complete: bool,
    degraded: Option<String>,
}

// A global revision is not an authorization-scoped version. Check the actual
// revision separately, then compare precisely the fields covered by the contract.
fn read(
    c: &Case,
    auth: &AuthorityToken,
    mut req: QueryRequest,
) -> Result<(Page, Hash32), KernelError> {
    req.token = auth.clone();
    let QueryOutcome::Done {
        data,
        revision,
        view_version,
        complete,
        degraded,
    } = c.rt.query(&c.store, &c.packs, req)?
    else {
        panic!("unexpected continuation")
    };
    assert_eq!(revision, c.snapshot().revision());
    Ok((
        Page {
            data,
            complete,
            degraded,
        },
        view_version,
    ))
}

fn rows(c: &Case, auth: &AuthorityToken, req: QueryRequest) -> Value {
    let (page, _) = read(c, auth, req).unwrap();
    assert!(page.complete && page.degraded.is_none());
    page.data
}

fn item(name: &str, id: &str) -> QueryRequest {
    query(&format!("self.visibility.{name}"), [("item", node(id))])
}

fn page(after: i64) -> QueryRequest {
    query("self.visibility.Page", [("after", Int(after))])
}

fn totals() -> QueryRequest {
    query("self.visibility.Totals", [])
}

fn ranking(c: &Case, auth: &AuthorityToken) -> Value {
    let List(summary) = rows(c, auth, totals()) else {
        panic!()
    };
    let [Value::Map(fields)] = summary.as_slice() else {
        panic!()
    };
    let (first_page, _) = read(c, auth, page(0)).unwrap();
    assert!(!first_page.complete && first_page.degraded.is_none());
    let List(entries) = first_page.data else {
        panic!()
    };
    let [Value::Map(first), Value::Map(second)] = entries.as_slice() else {
        panic!()
    };
    List(vec![map([
        ("total", fields["total"].clone()),
        ("first", first["rank"].clone()),
        ("second", second["rank"].clone()),
    ])])
}

fn expected(model: &Case, granted: bool) -> Value {
    rows(
        model,
        &observer(),
        query(
            "self.visibility.Expected",
            [("copy", node("left")), ("granted", Bool(granted))],
        ),
    )
}

fn add_row(rank: i64, team: &str) -> CommandCall {
    call(
        "self.visibility.AddRow",
        [("rank", Int(rank)), ("team", text(team))],
    )
}

fn link(id: &str, source: &str, target: &str, team: &str) -> CommandCall {
    call(
        "self.visibility.Attach",
        [
            ("source", node(source)),
            ("target", node(target)),
            ("id", text(id)),
            ("team", text(team)),
        ],
    )
}

fn denied_like_absent(c: &Case, auth: &AuthorityToken, denied: QueryRequest, absent: QueryRequest) {
    let error = read(c, auth, denied).unwrap_err();
    assert_eq!(error.code, ErrorCode::NotFound);
    assert_eq!(error, read(c, auth, absent).unwrap_err());
}

fn compare_public(a: &Case, b: &Case, auth: &AuthorityToken, same_version: bool) {
    let (stats, _) = read(a, auth, totals()).unwrap();
    assert_eq!(
        stats.data,
        List(vec![map([("rows", Int(3)), ("total", Int(12))])])
    );
    for (after, ids, complete) in [
        (0, vec![("alpha", 2), ("beta", 4)], false),
        (4, vec![("gamma", 6)], true),
    ] {
        let (p, _) = read(a, auth, page(after)).unwrap();
        assert_eq!(p.complete, complete);
        assert_eq!(
            p.data,
            List(
                ids.into_iter()
                    .map(|(id, rank)| map([("item", node(id)), ("rank", Int(rank))]))
                    .collect()
            )
        );
    }
    for req in [
        totals(),
        page(0),
        page(4),
        item("Neighbors", "alpha"),
        item("Neighbors", "beta"),
    ] {
        let (left, version) = read(a, auth, req.clone()).unwrap();
        let (right, other_version) = read(b, auth, req.clone()).unwrap();
        assert_eq!(left, right, "{}", req.query);
        if same_version {
            assert_eq!(version, other_version);
        }
        // Compare the observable scan-budget boundary, including truncated
        // pages and errors. No inference about timing or raw storage I/O.
        for scans in 0..=6 {
            let mut limited = req.clone();
            limited.budget.max_scans = scans;
            let result = |c| {
                read(c, auth, limited.clone()).map(|(page, limited_version)| {
                    if same_version {
                        assert_eq!(limited_version, version);
                    }
                    page
                })
            };
            let baseline = result(a);
            assert_eq!(baseline, result(b), "{} at {scans} scans", req.query);
            if scans == 6 {
                assert_eq!(baseline.as_ref().unwrap(), &left);
            }
            if scans == 5 && req.query == "self.visibility.Totals" {
                assert_eq!(baseline.unwrap_err().code, ErrorCode::BudgetExceeded);
            }
        }
    }
}

#[test]
fn unreadable_scope() {
    let hidden = ScopeId("other".into());
    let baseline = world();
    let model = world();
    for rank in [1, 3, 7] {
        let c = world();
        let mut extra = add_row(rank, "blue");
        extra.scope = hidden.clone();
        commit(&c, "extra", vec![extra]);
        let c = reopen(c);
        commit(
            &model,
            &format!("rank-{rank}"),
            vec![call(
                "self.visibility.Vary",
                [
                    ("copy", node("left")),
                    ("rank", Int(rank)),
                    ("present", Bool(true)),
                ],
            )],
        );
        let mut full = observer();
        full.scope_grants
            .insert(hidden.clone(), observer().scope_grants[&scope()].clone());
        // Positive control: the hidden row exists, is indexed, and changes the sum.
        assert_eq!(ranking(&c, &full), expected(&model, true));
        assert_ne!(ranking(&c, &full), ranking(&baseline, &full));
        assert_ne!(
            read(&c, &full, totals()).unwrap().1,
            read(&baseline, &full, totals()).unwrap().1
        );
        for write_only in [false, true] {
            let mut auth = observer();
            if write_only {
                auth.scope_grants.insert(
                    hidden.clone(),
                    ScopeGrant {
                        perms: [ActionPerm::Write].into(),
                        ..Default::default()
                    },
                );
            }
            compare_public(&baseline, &c, &auth, true);
            assert_eq!(ranking(&c, &auth), expected(&model, false));
            let mut denied = item("Rank", "extra");
            denied.params.insert(
                "item".into(),
                Ref(EntityRef::Persistent {
                    scope: hidden.clone(),
                    id: EntityId::Node(NodeId("extra".into())),
                }),
            );
            assert_eq!(
                read(&baseline, &auth, denied.clone()),
                read(&c, &auth, denied.clone())
            );
            assert_eq!(
                rows(&c, &full, denied.clone()),
                List(vec![map([("rank", Int(rank))])])
            );
            denied_like_absent(&c, &auth, denied, item("Rank", "missing"));
        }
    }
}

#[test]
fn tagged_nodes_and_edges() {
    let baseline = world();
    let auth = team_reader();
    for rank in [1, 3, 7] {
        let c = world();
        commit(
            &c,
            "noise",
            vec![
                add_row(rank, "red"),
                link("hiddenSource", "extra", "alpha", "blue"),
                link("hiddenTarget", "alpha", "extra", "blue"),
                link("hiddenEdge", "alpha", "beta", "red"),
            ],
        );
        let c = reopen(c);
        compare_public(&baseline, &c, &auth, false);
        denied_like_absent(&c, &auth, item("Rank", "extra"), item("Rank", "missing"));
        let relation = |id| query("self.visibility.Relation", [("link", Ref(edge_ref(id)))]);
        for id in ["hiddenSource", "hiddenTarget", "hiddenEdge"] {
            denied_like_absent(&c, &auth, relation(id), relation("missing"));
        }
        let neighbors = |reader| rows(&c, reader, item("Neighbors", "alpha"));
        let counts = |i, o, total| {
            List(vec![map([
                ("incoming", Int(i)),
                ("outgoing", Int(o)),
                ("total", Int(total)),
            ])])
        };
        assert_eq!(neighbors(&auth), counts(0, 1, 4));
        assert_eq!(neighbors(&observer()), counts(1, 3, 8 + rank));
        assert_eq!(
            rows(&c, &observer(), totals()),
            List(vec![map([("rows", Int(4)), ("total", Int(12 + rank))])])
        );
    }
}

#[test]
fn hidden_components_and_index_fields() {
    let baseline = world();
    let mut auth = observer();
    let grant = auth.scope_grants.get_mut(&scope()).unwrap();
    grant
        .hidden_comps
        .insert(baseline.id("self.visibility.Detail"));
    grant
        .redacted_fields
        .insert(baseline.id("self.visibility.Item"), ["note".into()].into());
    for amount in [-1, 1] {
        let c = world();
        commit(
            &c,
            "note",
            vec![call(
                "self.visibility.Annotate",
                [("item", node("alpha")), ("amount", Int(amount))],
            )],
        );
        let c = reopen(c);
        compare_public(&baseline, &c, &auth, false);
        let detail = |reader| rows(&c, reader, item("HasDetail", "alpha"));
        assert_eq!(detail(&auth), List(vec![map([("hasDetail", Bool(false))])]));
        assert_eq!(
            detail(&observer()),
            List(vec![map([("hasDetail", Bool(true))])])
        );
        let note = item("Note", "alpha");
        let error = read(&c, &auth, note.clone()).unwrap_err();
        assert_eq!(error.code, ErrorCode::NotFound);
        assert_eq!(error, read(&baseline, &auth, note.clone()).unwrap_err());
        assert_eq!(
            rows(&c, &observer(), note),
            List(vec![map([("note", Int(amount))])])
        );
        for name in ["NoteOrder", "NoteFilter"] {
            let req = query(&format!("self.visibility.{name}"), []);
            for case in [&baseline, &c] {
                assert_eq!(rows(case, &auth, req.clone()), List(vec![]));
            }
            let (page, _) = read(&c, &observer(), req).unwrap();
            if name == "NoteOrder" {
                let first = if amount < 0 { "alpha" } else { "beta" };
                let List(items) = page.data else { panic!() };
                assert_eq!(items[0], map([("item", node(first))]));
            } else {
                let visible = if amount > 0 {
                    vec![map([("item", node("alpha"))])]
                } else {
                    vec![]
                };
                assert_eq!(page.data, List(visible));
            }
        }
    }
}

#[test]
fn restricted_write_is_atomic() {
    // Annotate writes Item.note first, then attaches Detail. If the second
    // write is denied, the first one and its index update must also vanish.
    let c = world();
    let original = c.batch(
        "annotate",
        vec![call(
            "self.visibility.Annotate",
            [("item", node("alpha")), ("amount", Int(9))],
        )],
    );
    let initial = c.snapshot().scope_root_hash(&scope()).unwrap();
    let outbox = c.store.read_outbox(0, 32).unwrap();
    let mut read_only = token();
    read_only.scope_grants.get_mut(&scope()).unwrap().perms = [ActionPerm::Read].into();
    let mut field = token();
    field
        .scope_grants
        .get_mut(&scope())
        .unwrap()
        .redacted_fields
        .insert(c.id("self.visibility.Item"), ["note".into()].into());
    let mut component = token();
    component
        .scope_grants
        .get_mut(&scope())
        .unwrap()
        .hidden_comps
        .insert(c.id("self.visibility.Detail"));
    for auth in [read_only, field, component] {
        let mut req = original.clone();
        req.token = auth;
        assert_eq!(
            c.rt.apply(&c.store, &c.packs, req).unwrap_err().code,
            ErrorCode::Unauthorized
        );
        assert_eq!(c.snapshot().revision(), original.expected_rev);
        assert_eq!(c.snapshot().scope_root_hash(&scope()).unwrap(), initial);
        assert!(c.store.get_receipt("annotate").unwrap().is_none());
        assert_eq!(c.store.read_outbox(0, 32).unwrap(), outbox);
        assert_eq!(
            rows(&c, &observer(), item("Note", "alpha")),
            List(vec![map([("note", Int(0))])])
        );
        assert_eq!(
            rows(&c, &observer(), query("self.visibility.NoteFilter", [])),
            List(vec![])
        );
    }
    assert!(matches!(
        c.apply(original),
        ApplyOutcome::Committed {
            replayed: false,
            ..
        }
    ));
    assert_eq!(
        rows(&c, &observer(), query("self.visibility.NoteFilter", [])),
        List(vec![map([("item", node("alpha"))])])
    );
}
