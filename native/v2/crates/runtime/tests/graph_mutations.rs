use meanwhile_blueprint::{BlueprintDoc, CompiledPackSet};
use meanwhile_compiler::PlanCache;
use meanwhile_compute::OperatorRegistry;
use meanwhile_model::*;
use meanwhile_runtime::*;
use meanwhile_store::{initialize_nodes, MemoryBackend, Snapshot, WorldStore};
use std::sync::Arc;
use ErrorCode::{BudgetExceeded, GuardRejected, NotFound, Unauthorized};
use Value::{Int, List, Ref, Str};

const DOC: &str = r#"format: meanwhile.blueprint/2
pack: { id: graph, version: 1 }
components:
  Label:
    target: node
    fields: { name: { type: str }, seen: { type: bool, default: false } }
  Link:
    target: edge
    edge_index: true
    fields: { weight: { type: int } }
indexes:
  weights: { target: Link, order_by: [weight, entity_id] }
search_indexes:
  names: { target: Label, fields: [name], analyzers: [token_bm25] }
actions:
  Bare:
    params: { key: str }
    required_perm: write
    body:
      - { op: create_node, id: key }
  Attach:
    params: { existing: 'ref(node)', key: str, text: str }
    required_perm: write
    body:
      - { op: create_node, id: key, bind: made, components: { Label: { name: text } } }
      - { op: guard, expr: 'get(made, Label.name) == text and not get(made, Label.seen)' }
      - { op: create_edge, id: '"e"', from: made, to: existing, bind: link, components: { Link: { weight: '1' } } }
      - { op: set_field, target: link, component: Link, field: weight, value: 'get(link, Link.weight) + 1' }
      - op: for_each
        seed: existing
        limit: 1
        graph:
          op: neighbors
          direction: incoming
          edge_filter: { primary_comp: Link }
          edge_guard: 'get(edge, Link.weight) == 2'
          limit: 2
        body:
          - { op: guard, expr: 'node == made' }
          - { op: set_field, target: node, component: Label, field: seen, value: 'true' }
      - { op: guard, expr: 'get(made, Label.seen)' }
  Connect:
    params: { item: 'ref(node)', existing: 'ref(node)' }
    required_perm: write
    body:
      - { op: create_edge, id: '"e"', from: item, to: existing, components: { Link: { weight: '1' } } }
  Edit:
    params: { item: 'ref(node)', link: 'ref(edge)' }
    required_perm: write
    body:
      - { op: patch, target: item, component: Label, fields: { name: '"beta"' } }
      - { op: set_field, target: link, component: Link, field: weight, value: 'get(link, Link.weight) + 1' }
  Unlink:
    params: { link: 'ref(edge)', existing: 'ref(node)' }
    required_perm: write
    body:
      - { op: delete_edge, target: link }
      - op: for_each
        seed: existing
        limit: 1
        graph: { op: neighbors, direction: incoming, limit: 2 }
        body: [{ op: guard, expr: 'false' }]
  Remove:
    params: { item: 'ref(node)' }
    required_perm: write
    body:
      - { op: delete_node, target: item }
views:
  Sources:
    params: { root: 'ref(node)' }
    body:
      - op: graph_op
        seed: root
        graph: { op: neighbors, direction: incoming, edge_filter: { primary_comp: Link }, limit: 2 }
      - { op: project, fields: { item: node, name: 'get(node, Label.name)' } }
"#;

fn scope() -> ScopeId {
    ScopeId("main".into())
}

fn token() -> AuthorityToken {
    let grant = ScopeGrant {
        perms: [ActionPerm::Read, ActionPerm::Write].into(),
        ..Default::default()
    };
    AuthorityToken {
        principal: "test".into(),
        purpose: Purpose::UserWrite,
        auth_epoch: 1,
        scope_grants: [(scope(), grant)].into(),
    }
}

fn node(key: &str) -> EntityRef {
    EntityRef::Persistent {
        scope: scope(),
        id: EntityId::Node(NodeId(key.into())),
    }
}

fn edge() -> EntityRef {
    EntityRef::Persistent {
        scope: scope(),
        id: EntityId::Edge(EdgeId("e".into())),
    }
}

fn call<const N: usize>(name: &str, args: [(&str, Value); N]) -> CommandCall {
    CommandCall {
        scope: scope(),
        action: format!("graph.{name}"),
        args: args.into_iter().map(|(k, v)| (k.into(), v)).collect(),
    }
}

fn bare(key: &str) -> CommandCall {
    call("Bare", [("key", Str(key.into()))])
}

fn attach() -> CommandCall {
    call(
        "Attach",
        [
            ("existing", Ref(node("root"))),
            ("key", Str("child".into())),
            ("text", Str("alpha".into())),
        ],
    )
}

fn connect() -> CommandCall {
    call(
        "Connect",
        [
            ("item", Ref(node("child"))),
            ("existing", Ref(node("root"))),
        ],
    )
}

fn edit() -> CommandCall {
    call(
        "Edit",
        [("item", Ref(node("child"))), ("link", Ref(edge()))],
    )
}

fn unlink() -> CommandCall {
    call(
        "Unlink",
        [("link", Ref(edge())), ("existing", Ref(node("root")))],
    )
}

fn remove(key: &str) -> CommandCall {
    call("Remove", [("item", Ref(node(key)))])
}

struct Graph {
    rt: RuntimeEngine,
    packs: Arc<CompiledPackSet>,
    store: MemoryBackend,
}

impl Graph {
    fn new() -> Self {
        let cache = Arc::new(PlanCache::new(1));
        let packs = cache
            .get_or_compile(&[BlueprintDoc::from_yaml(DOC).unwrap()])
            .unwrap();
        Self::with_pack(cache, packs)
    }

    fn with_pack(cache: Arc<PlanCache>, packs: Arc<CompiledPackSet>) -> Self {
        let store = MemoryBackend::new(&packs, vec![]);
        initialize_nodes(&store, [(scope(), [NodeId("root".into())].into())].into()).unwrap();
        Self {
            rt: RuntimeEngine::new(cache, OperatorRegistry::with_builtins()),
            packs,
            store,
        }
    }

    fn head(&self) -> Box<dyn Snapshot> {
        self.store.open_snapshot("main", None).unwrap()
    }

    fn batch(&self, id: &str, commands: Vec<CommandCall>) -> ApplyRequest {
        ApplyRequest {
            branch: "main".into(),
            expected_rev: self.head().revision(),
            token: token(),
            batch: CommandBatch {
                request_id: id.into(),
                commands,
                overlays: vec![],
                budget: BudgetLimit::default(),
                preview: false,
            },
        }
    }

    #[track_caller]
    fn apply(&self, req: ApplyRequest) -> (Revision, bool) {
        let ApplyOutcome::Committed {
            revision, replayed, ..
        } = self.rt.apply(&self.store, &self.packs, req).unwrap()
        else {
            panic!("unexpected suspension")
        };
        (revision, replayed)
    }

    #[track_caller]
    fn commit(&self, id: &str, commands: Vec<CommandCall>) -> Revision {
        let (revision, replayed) = self.apply(self.batch(id, commands));
        assert!(!replayed);
        assert_eq!(self.head().revision(), revision);
        revision
    }

    #[track_caller]
    fn reject(&self, req: ApplyRequest, expected: ErrorCode) -> KernelError {
        let before = self.head();
        let outbox = self.store.outbox();
        let id = req.batch.request_id.clone();
        let receipt = self.store.get_receipt(&id).unwrap();
        let err = self.rt.apply(&self.store, &self.packs, req).unwrap_err();
        assert_eq!(err.code, expected, "{id}: {err}");
        let after = self.head();
        assert_eq!(after.revision(), before.revision());
        assert_eq!(
            after.scope_root_hash(&scope()).unwrap(),
            before.scope_root_hash(&scope()).unwrap()
        );
        assert_eq!(self.store.outbox(), outbox);
        assert_eq!(self.store.get_receipt(&id).unwrap(), receipt);
        err
    }

    // Check physical rows too. A query can filter out stale entries for missing entities.
    #[track_caller]
    fn assert_graph(&self, at: Option<Revision>, expected: Option<(&str, i64)>) {
        let snap = self.store.open_snapshot("main", at).unwrap();
        let req = QueryRequest {
            branch: "main".into(),
            at,
            token: token(),
            query: "graph.Sources".into(),
            params: [("root".into(), Ref(node("root")))].into(),
            overlays: vec![],
            budget: BudgetLimit::default(),
        };
        let QueryOutcome::Done {
            data,
            complete: true,
            revision,
            ..
        } = self.rt.query(&self.store, &self.packs, req).unwrap()
        else {
            panic!("expected a complete graph query")
        };
        assert_eq!(revision, snap.revision());
        let child = snap.read_node(&scope(), &NodeId("child".into())).unwrap();
        let link = snap.read_edge(&scope(), &EdgeId("e".into())).unwrap();
        let rows = snap
            .read_ordered_entries(&scope(), "graph.weights", &[])
            .unwrap();
        assert_eq!(child.is_some(), expected.is_some());
        if let Some((name, weight)) = expected {
            let link = link.expect("missing edge");
            let component = self.packs.comp_by_name["graph.Link"];
            assert_eq!(
                link.components[&component],
                Value::Map([("weight".into(), Int(weight))].into())
            );
            let fields = [
                ("item".into(), Ref(node("child"))),
                ("name".into(), Str(name.into())),
            ];
            assert_eq!(data, List(vec![Value::Map(fields.into())]));
            assert_eq!(
                rows,
                [IndexHit {
                    entity: edge(),
                    sort_key: vec![Int(weight)]
                }]
            );
        } else {
            assert!(link.is_none());
            assert_eq!(data, List(vec![]));
            assert!(rows.is_empty());
        }
        let documents = snap.read_search_documents(&scope(), "graph.names").unwrap();
        if let Some((name, _)) = expected {
            assert_eq!(documents, [(node("child"), name.to_owned())]);
        } else {
            assert!(documents.is_empty(), "{revision:?}");
        }
    }
}

#[test]
fn same_batch_refs_work_in_preview_commit_and_replay_after_deletion() {
    let g = Graph::new();
    let mut request = g.batch("attach", vec![attach(), edit()]);
    request.batch.preview = true;
    assert_eq!(g.apply(request.clone()), (request.expected_rev, false));
    assert_eq!(g.head().revision(), request.expected_rev);
    g.assert_graph(None, None);
    assert!(g.store.get_receipt("attach").unwrap().is_none());
    assert!(g.store.outbox().is_empty());

    request.batch.preview = false;
    let (created, replayed) = g.apply(request.clone());
    assert!(!replayed);
    g.assert_graph(None, Some(("beta", 3)));

    let removed = g.commit("remove", vec![unlink(), remove("child")]);
    let outbox = g.store.outbox();
    assert_eq!(g.apply(request.clone()), (created, true));
    request.batch.commands.pop();
    g.reject(request, ErrorCode::IdempotencyConflict);
    assert_eq!(g.head().revision(), removed);
    assert_eq!(g.store.outbox(), outbox);
    g.assert_graph(None, None);
}

#[test]
fn historical_queries_and_physical_indexes_follow_each_revision() {
    let g = Graph::new();
    let empty = g.head().revision();
    let added = g.commit("attach", vec![attach()]);
    let changed = g.commit("edit", vec![edit()]);
    let removed = g.commit("remove", vec![unlink(), remove("child")]);

    g.assert_graph(Some(empty), None);
    g.assert_graph(Some(added), Some(("alpha", 2)));
    g.assert_graph(Some(changed), Some(("beta", 3)));
    g.assert_graph(Some(removed), None);
}

#[test]
fn deleting_new_entities_in_order_leaves_no_live_rows() {
    let g = Graph::new();
    g.commit(
        "transient",
        vec![attach(), edit(), unlink(), remove("child")],
    );
    g.assert_graph(None, None);
    assert!(g.store.outbox().is_empty());
    g.reject(g.batch("reuse", vec![bare("child")]), GuardRejected);
}

#[test]
fn incident_edges_block_both_endpoints_and_failed_deletes_roll_back() {
    let g = Graph::new();
    for endpoint in ["root", "child"] {
        for preview in [true, false] {
            let mut req = g.batch("attach", vec![attach(), remove(endpoint)]);
            req.batch.preview = preview;
            g.reject(req, GuardRejected);
        }
    }
    g.commit("attach", vec![attach()]);
    for endpoint in ["root", "child"] {
        g.reject(
            g.batch("blocked", vec![edit(), remove(endpoint)]),
            GuardRejected,
        );
    }
    for commands in [
        vec![unlink(), edit()],
        vec![unlink(), remove("child"), remove("child")],
    ] {
        g.reject(g.batch("stale", commands), NotFound);
    }
    g.assert_graph(None, Some(("alpha", 2)));
}

#[test]
fn duplicate_and_retired_ids_are_unavailable_in_this_and_later_batches() {
    let g = Graph::new();
    g.reject(g.batch("blank", vec![bare(" ")]), ErrorCode::SchemaInvalid);
    for commands in [
        vec![bare("x"), bare("x")],
        vec![bare("x"), remove("x"), bare("x")],
        vec![attach(), connect()],
        vec![attach(), unlink(), connect()],
    ] {
        g.reject(g.batch("duplicate", commands), GuardRejected);
    }
    g.commit("attach", vec![attach()]);
    for commands in [
        vec![bare("child")],
        vec![connect()],
        vec![unlink(), connect()],
        vec![unlink(), remove("child"), bare("child")],
    ] {
        g.reject(g.batch("duplicate", commands), GuardRejected);
    }
    g.commit("unlink", vec![unlink()]);
    g.reject(g.batch("reuse-edge", vec![connect()]), GuardRejected);
    g.commit("remove", vec![remove("child")]);
    g.reject(g.batch("reuse-node", vec![bare("child")]), GuardRejected);
}

#[test]
fn partial_grants_cannot_probe_ids_or_erase_hidden_data() {
    let g = Graph::new();
    g.commit("attach", vec![attach()]);
    let deny = |command, grant: &ScopeGrant| {
        let mut req = g.batch("restricted", vec![command]);
        req.token.scope_grants.insert(scope(), grant.clone());
        g.reject(req, Unauthorized);
    };
    let full = token().scope_grants[&scope()].clone();
    let mut restricted = full.clone();
    restricted.allowed_tags = Some(Default::default());
    deny(bare("fresh"), &restricted);
    deny(bare("child"), &restricted);

    let link = g.packs.comp_by_name["graph.Link"];
    let mut hidden = full.clone();
    hidden.hidden_comps.insert(link);
    deny(connect(), &hidden);
    let mut redacted = full.clone();
    redacted
        .redacted_fields
        .insert(link, ["weight".into()].into());
    deny(unlink(), &redacted);
    g.commit("unlink", vec![unlink()]);
    let label = g.packs.comp_by_name["graph.Label"];
    redacted.redacted_fields = [(label, ["name".into()].into())].into();
    deny(remove("child"), &redacted);
    let mut read_only = full;
    read_only.perms.remove(&ActionPerm::Write);
    deny(bare("fresh"), &read_only);
}

#[test]
fn protected_entities_and_foreign_endpoints_are_off_limits() {
    let mut g = Graph::new();
    g.rt = g.rt.with_protected_entities([node("root"), edge()].into());
    g.reject(g.batch("protected", vec![remove("root")]), Unauthorized);
    let mut req = g.batch("foreign", vec![attach()]);
    let other = ScopeId("other".into());
    req.batch.commands[0].scope = other.clone();
    req.token
        .scope_grants
        .insert(other, token().scope_grants[&scope()].clone());
    g.reject(req, Unauthorized);
    g.commit("attach", vec![attach()]);
    g.reject(g.batch("protected", vec![unlink()]), Unauthorized);
    g.assert_graph(None, Some(("alpha", 2)));
}

#[test]
fn structural_edits_charge_entity_byte_and_scan_budgets() {
    let g = Graph::new();
    let mut req = g.batch("limited", vec![bare("child"), connect()]);
    req.batch.budget.max_nodes = 1;
    g.reject(req, BudgetExceeded);
    let mut req = g.batch("limited", vec![bare("child")]);
    req.batch.budget.max_bytes = 0;
    g.reject(req, BudgetExceeded);
    g.commit("limited", vec![bare("child"), connect()]);
    let mut req = g.batch("scan", vec![remove("root")]);
    req.batch.budget.max_scans = 0;
    g.reject(req, BudgetExceeded);
    let mut req = g.batch("delete", vec![unlink(), remove("child")]);
    req.batch.budget.max_nodes = 1;
    g.reject(req, BudgetExceeded);
    g.commit("delete", vec![unlink(), remove("child")]);
}

fn mw_graph() -> Graph {
    let doc = meanwhile_blueprint::mw::parse(
        r#"
        pack graph @1
        component Counter on node { n: int }
        component Link on edge indexed { weight: int }
        action Build(root: node, key: str) requires write {
            create node as child id key
            patch child:Counter { n: 2 }
            let before = child:Counter.n
            set child:Counter.n = 9
            create edge from root to child as first id "a"
            patch first:Link { weight: before }
            create edge from first.source() to first.target() as second id "b"
            patch second:Link { weight: before + 1 }
            check first:Link.weight == 2 and second:Link.weight == 3
            for arc in root -> Link scan 3 limit 2 {
                let old = arc:Link.weight
                set arc:Link.weight = old * 10
                check arc:Link.weight == old * 10
            }
            let old = child:Counter.n
            check old == 9 and before == 2
        }
        action Reject(root: node, allowed: bool) requires write {
            guard root has Counter
            guard allowed else "未授权"
            guard false
            guard false else "too late"
        }
        action Reverse(child: node, root: node) requires write {
            for arc in child <- Link scan 3 limit 2 {
                check arc.source() == root and arc.target() == child
                set arc:Link.weight = arc:Link.weight + 1
            }
        }
        action SmallScan(root: node) requires write {
            for arc in root -> Link scan 1 limit 2 { check false }
        }
        action SmallLimit(root: node) requires write {
            for arc in root -> Link scan 3 limit 1 { check false }
        }
    "#,
    )
    .unwrap();
    Graph::with_pack(
        Arc::new(PlanCache::new(1)),
        meanwhile_compiler::compile_mw(&[doc]).unwrap(),
    )
}

fn build() -> CommandCall {
    call(
        "Build",
        [("root", Ref(node("root"))), ("key", Str("child".into()))],
    )
}

#[test]
fn mw_guard_reasons_preserve_order_and_roll_back_creations() {
    let g = mw_graph();
    for (key, allowed, message) in [
        ("root", false, "guard rejected"),
        ("child", false, "未授权"),
        ("child", true, "guard rejected"),
    ] {
        let reject = call(
            "Reject",
            [("root", Ref(node(key))), ("allowed", Value::Bool(allowed))],
        );
        let err = g.reject(g.batch("rollback", vec![build(), reject]), GuardRejected);
        assert_eq!(err.message, message);
        assert!(err.span.unwrap().rule.starts_with("actions.Reject."));
        assert!(g
            .head()
            .read_node(&scope(), &NodeId("child".into()))
            .unwrap()
            .is_none());
    }
    g.commit("success", vec![build()]);
}

#[test]
fn mw_edge_loops_keep_parallel_ids_scope_and_visibility_and_reject_truncation() {
    let g = mw_graph();
    g.commit("create", vec![build()]);
    let link = g.packs.comp_by_name["graph.Link"];
    let weights = || {
        ["a", "b"].map(|key| {
            let e = g
                .head()
                .read_edge(&scope(), &EdgeId(key.into()))
                .unwrap()
                .unwrap();
            e.components[&link].clone()
        })
    };
    let weight = |n| Value::Map([("weight".into(), Int(n))].into());
    assert_eq!(weights(), [weight(20), weight(30)]);
    for action in ["SmallScan", "SmallLimit"] {
        g.reject(
            g.batch(action, vec![call(action, [("root", Ref(node("root")))])]),
            BudgetExceeded,
        );
    }
    let reverse = || {
        call(
            "Reverse",
            [("child", Ref(node("child"))), ("root", Ref(node("root")))],
        )
    };
    let mut limited = g.batch("limited", vec![reverse()]);
    limited.batch.budget.max_scans = 1;
    g.reject(limited, BudgetExceeded);
    let mut hidden = g.batch("hidden", vec![reverse()]);
    hidden
        .token
        .scope_grants
        .get_mut(&scope())
        .unwrap()
        .hidden_comps
        .insert(link);
    hidden.batch.budget.max_scans = 0;
    g.apply(hidden);
    assert_eq!(weights(), [weight(20), weight(30)]);
    g.commit("reverse", vec![reverse()]);
    assert_eq!(weights(), [weight(21), weight(31)]);
}
