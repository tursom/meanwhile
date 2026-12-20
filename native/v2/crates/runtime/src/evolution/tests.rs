use super::*;
use meanwhile_compiler::{compile_inherited, compile_pack_set};
use meanwhile_store::{
    BlueprintChange, BlueprintLock, MemoryBackend, Receipt, ScopedChangeSet, WorldStore,
};
use std::sync::Arc;

const TRANSFORM: &str = "components:
  Item:
    target: any
    fields: {name: {type: str}, scaled: {type: int, min: 0}}
migrations:
  - id: convert
    from: 1
    to: 2
    params: {factor: {type: int, min: 1}, bias: {type: int, default: 3}}
    steps:
      - op: transform_component
        component: Item
        fields: {name: old.label, scaled: 'old.units * params.factor + params.bias'}
    assertions:
      - {component: Item, expr: 'new.scaled > 3'}
indexes:
  order: {target: Item, where: 'scaled > 6', order_by: [scaled, entity_id]}
search_indexes:
  text: {target: Item, fields: [name], analyzers: [token_bm25]}";

fn factor(input: Scalar) -> Options {
    Options {
        migration_params: BTreeMap::from([(
            "test.pkg".into(),
            BTreeMap::from([("convert".into(), BTreeMap::from([("factor".into(), input)]))]),
        )]),
        ..Options::default()
    }
}

#[test]
fn transform_uses_old_slots_defaults_and_checked_vm_then_rebuilds_from_new_fields() {
    let f = Fixture::new(SOURCE, Some(2));
    let docs = [doc(2, TRANSFORM)];
    let result = f.prepare(&docs, &factor(Scalar::Int(2)), &token()).unwrap();
    assert!(result.rebuild);
    assert_eq!(
        result.effects.indexes_rebuilt,
        ["test.pkg.order", "test.pkg.text"]
    );
    assert_eq!(result.rows.len(), 4);
    assert_eq!(result.rows[2].kind, "index_tombstone");
    assert_eq!(result.patches.len(), 2);
    let PatchOp::SetComponent {
        value: Value::Map(fields),
        ..
    } = &result.patches[0]
    else {
        panic!()
    };
    assert_eq!(fields["scaled"], Value::Int(7));
    assert_eq!(fields["name"], Value::Str("red ink".into()));
    let Value::Map(row) = &result.rows[0].payload else {
        panic!()
    };
    assert_eq!(row["key"], Value::List(vec![Value::Int(7)]));
    let Value::Map(search) = &result.rows[1].payload else {
        panic!()
    };
    assert_eq!(search.len(), 2);
    assert_eq!(search["index"], Value::Str("test.pkg.text".into()));
    assert_eq!(search["document"], fields["name"]);
    // Preparing has no side effects. The source still exposes only old names.
    let node = f
        .snapshot
        .read_node(&ScopeId("s".into()), &NodeId("isolated".into()))
        .unwrap()
        .unwrap();
    assert_eq!(node.components.values().next(), Some(&item(2)));
    assert!(f.upgrade(TRANSFORM).is_err());
    for value in [
        Scalar::Int(0),
        Scalar::Bool(true),
        Scalar::Str("2".into()),
        Scalar::Int(i64::MAX),
    ] {
        assert!(f.prepare(&docs, &factor(value), &token()).is_err());
    }
    let bad = [doc(
        2,
        &TRANSFORM.replace("new.scaled > 3", "new.scaled > 6"),
    )];
    assert_eq!(
        f.prepare(&bad, &factor(Scalar::Int(2)), &token())
            .unwrap_err()
            .code,
        ErrorCode::GuardRejected
    );
}

#[test]
fn same_version_needs_source_digest_and_unused_input_is_refused() {
    let f = Fixture::new(SOURCE, Some(2));
    let digest = format!("sha256:{}", "a".repeat(64));
    let body = TRANSFORM.replace("to: 2", &format!("to: 1\n    from_doc_id: {digest}"));
    let docs = [doc(1, &body)];
    let mut options = factor(Scalar::Int(2));
    assert!(f.prepare(&docs, &options, &token()).is_err());
    options.source_doc_ids.insert("test.pkg".into(), digest);
    assert_eq!(
        f.prepare(&docs, &options, &token()).unwrap().patches.len(),
        2
    );
    options
        .migration_params
        .get_mut("test.pkg")
        .unwrap()
        .get_mut("convert")
        .unwrap()
        .insert("unused".into(), Scalar::Int(2));
    assert!(f.prepare(&docs, &options, &token()).is_err());
}

#[test]
fn changed_filter_at_same_plan_id_rebuilds_and_matches_normal_pipeline() {
    let source = format!("{SOURCE}\nindexes:\n  order: {{target: Item, where: 'units > 0', order_by: [units]}}\nsearch_indexes:\n  text: {{target: Item, fields: [label], analyzers: [token_bm25]}}");
    let f = Fixture::new(&source, Some(2));
    assert!(
        !f.upgrade(&source.replace("default: 2", "default: 4"))
            .unwrap()
            .effects
            .scan_required
    );
    let docs = [doc(2, &source.replace("units > 0", "units > 1"))];
    let result = f.prepare(&docs, &Options::default(), &token()).unwrap();
    assert!(result.rebuild && result.patches.is_empty());
    let after = compile_inherited(&docs, &f.before.comp_by_name).unwrap();
    let mut expected = Vec::new();
    f.snapshot
        .visit_entities(&mut |e, comps, _| {
            crate::rebuild_index_rows(&after, f.snapshot.as_ref(), e, comps, &mut expected)
        })
        .unwrap();
    assert_eq!(result.rows, expected);
    assert!(
        f.upgrade(&source.replace("token_bm25", "fuzzy_trigram"))
            .unwrap()
            .rebuild
    );
    let removed = f.upgrade(SOURCE).unwrap();
    assert!(removed.rebuild && removed.rows.is_empty());
}

#[test]
fn no_partial_visibility_and_no_per_instance_budget_reset() {
    let f = Fixture::new(SOURCE, Some(2));
    let docs = [doc(2, TRANSFORM)];
    let opts = factor(Scalar::Int(2));
    let mut restricted = token();
    restricted
        .scope_grants
        .values_mut()
        .next()
        .unwrap()
        .hidden_comps
        .insert(f.before.comp_by_name["test.pkg.Item"]);
    assert_eq!(
        f.prepare(&docs, &opts, &restricted).unwrap_err().code,
        ErrorCode::Unauthorized
    );
    let after = compile_inherited(&docs, &f.before.comp_by_name).unwrap();
    let auth = token();
    for limit in [
        BudgetLimit {
            max_steps: 4,
            ..Default::default()
        },
        BudgetLimit {
            max_scans: 2,
            ..Default::default()
        },
        BudgetLimit {
            max_vm_ops: 3,
            ..Default::default()
        },
        BudgetLimit {
            max_bytes: 100,
            ..Default::default()
        },
    ] {
        let mut budget = BudgetMeter::new(limit);
        let plan =
            plan::Plan::compile(&f.before, &after, &docs, &opts, &auth, &mut budget).unwrap();
        let run = Run {
            snapshot: f.snapshot.as_ref(),
            before: &f.before,
            after: &after,
            token: &auth,
            plan,
            budget,
            result: Prepared::default(),
        };
        assert_eq!(run.prepare().unwrap_err().code, ErrorCode::BudgetExceeded);
    }
}

const SOURCE: &str = "components:
  Item:
    target: any
    fields: {label: {type: str}, units: {type: int, default: 2}}";

fn doc(version: u32, body: &str) -> BlueprintDoc {
    BlueprintDoc::from_yaml(&format!(
        "format: meanwhile.blueprint/2\npack: {{id: test.pkg, version: {version}}}\n{body}"
    ))
    .unwrap()
}

fn token() -> AuthorityToken {
    AuthorityToken {
        principal: "owner".into(),
        purpose: Purpose::UserWrite,
        auth_epoch: 1,
        scope_grants: BTreeMap::from([(
            ScopeId("s".into()),
            ScopeGrant {
                perms: [ActionPerm::Read, ActionPerm::Write, ActionPerm::Author].into(),
                ..Default::default()
            },
        )]),
    }
}

fn item(units: i64) -> Value {
    Value::Map(Fields::from([
        ("label".into(), Value::Str("red ink".into())),
        ("units".into(), Value::Int(units)),
    ]))
}

struct Fixture {
    db: MemoryBackend,
    before: Arc<CompiledPackSet>,
    snapshot: Box<dyn Snapshot>,
}

fn lock(
    docs: &[BlueprintDoc],
    packs: &CompiledPackSet,
    source: Option<&BlueprintLock>,
) -> BlueprintLock {
    BlueprintLock {
        docs: docs
            .iter()
            .map(|d| String::from_utf8(d.canonical_bytes()).unwrap())
            .collect(),
        roots: docs.iter().map(|d| d.pack.id.clone()).collect(),
        layout: packs.comp_by_name.clone(),
        enum_layout: BlueprintLock::enum_layout_for(packs, source.map(|lock| &lock.enum_layout)),
        digest: packs.pack_digest,
        inherited: source.is_some(),
    }
}

impl Fixture {
    fn new(source: &str, units: Option<i64>) -> Self {
        Self::with_items(source, units.map(item), units.map(|_| item(1)))
    }

    fn with_items(source: &str, node: Option<Value>, edge: Option<Value>) -> Self {
        let docs = [doc(1, source)];
        let before = compile_pack_set(&docs).unwrap();
        let db = MemoryBackend::new_locked(&before, vec![], lock(&docs, &before, None)).unwrap();
        let comp = before.comp_by_name["test.pkg.Item"];
        let scope = ScopeId("s".into());
        let mut patches = Vec::new();
        for (name, value) in [("isolated", node), ("loop", None)] {
            let components = value
                .map(|v| Components::from([(comp, v)]))
                .unwrap_or_default();
            patches.push(PatchOp::PutNode {
                scope: scope.clone(),
                node: Node {
                    id: NodeId(name.into()),
                    generation: Generation(7),
                    components,
                },
            });
        }
        if let Some(value) = edge {
            patches.push(PatchOp::PutEdge {
                scope,
                edge: Edge {
                    id: EdgeId("loop".into()),
                    src: NodeId("loop".into()),
                    dst: NodeId("loop".into()),
                    generation: Generation(3),
                    components: Components::from([(comp, value)]),
                },
            });
        }
        db.commit(
            "main",
            Revision(0),
            ScopedChangeSet {
                patches,
                outbox: vec![],
            },
            Receipt {
                request_id: "seed".into(),
                request_digest: Hash32([0; 32]),
                revision: Revision(0),
                payload: Value::Null,
            },
        )
        .unwrap();
        let snapshot = db.open_snapshot("main", None).unwrap();
        Self {
            db,
            before,
            snapshot,
        }
    }

    fn prepare(
        &self,
        docs: &[BlueprintDoc],
        options: &Options,
        token: &AuthorityToken,
    ) -> ResultOf<Prepared> {
        let after = compile_inherited(docs, &self.before.comp_by_name).unwrap();
        prepare(
            self.snapshot.as_ref(),
            &self.before,
            &after,
            docs,
            token,
            options,
        )
    }

    fn upgrade(&self, body: &str) -> ResultOf<Prepared> {
        self.prepare(&[doc(2, body)], &Options::default(), &token())
    }
}

#[test]
fn packed_enum_fields_do_not_leak_through_views_or_bypass_permissions() {
    use crate::view::{view, WorkingSetOverlay};
    use meanwhile_compute::GraphView;
    let source = "enums:
  Status: {values: [ready, paused]}
components:
  Item:
    target: any
    fields: {state: {type: Status}, label: {type: str}}";
    let item = |state| {
        Value::Map(Fields::from([
            ("state".into(), state),
            ("label".into(), Value::Str("ready".into())),
        ]))
    };
    let logical = item(Value::Str("ready".into()));
    let f = Fixture::with_items(source, Some(logical.clone()), Some(logical.clone()));
    let comp = f.before.comp_by_name["test.pkg.Item"];
    let scope = ScopeId("s".into());
    let id = NodeId("isolated".into());
    let target = EntityRef::Persistent {
        scope: scope.clone(),
        id: EntityId::Node(id.clone()),
    };
    let edge = EdgeId("loop".into());
    let packed = item(Value::Int(1));
    let snap = f.snapshot.as_ref();
    assert_eq!(
        snap.packed_node(&scope, &id).unwrap().unwrap().components[&comp],
        packed
    );
    assert_eq!(
        snap.packed_edge(&scope, &edge).unwrap().unwrap().components[&comp],
        packed
    );
    assert_eq!(
        snap.read_edge(&scope, &edge).unwrap().unwrap().components[&comp],
        logical
    );
    let mut auth = token();
    let mut working = WorkingSetOverlay::new();
    let check = |auth: &AuthorityToken, working: &WorkingSetOverlay, state, component| {
        let v = view(snap, &f.before, auth, working, &[]).unwrap();
        assert_eq!(v.enum_field(&target, comp, "state").unwrap(), state);
        assert_eq!(v.component(target.clone(), comp).unwrap(), component);
    };
    check(&auth, &working, Some(Value::Int(1)), Some(logical.clone()));
    auth.scope_grants.get_mut(&scope).unwrap().allowed_tags =
        Some([("state".into(), ["ready".into()].into())].into());
    check(&auth, &working, Some(Value::Int(1)), Some(logical));
    let paused = item(Value::Str("paused".into()));
    working
        .components
        .insert(target.clone(), [(comp, paused.clone())].into());
    check(&auth, &working, None, None);
    auth.scope_grants.get_mut(&scope).unwrap().allowed_tags = None;
    check(&auth, &working, Some(Value::Int(0)), Some(paused));
    auth.scope_grants
        .get_mut(&scope)
        .unwrap()
        .redacted_fields
        .insert(comp, ["state".into()].into());
    check(
        &auth,
        &working,
        None,
        Some(Value::Map(Fields::from([(
            "label".into(),
            Value::Str("ready".into()),
        )]))),
    );
}

#[test]
fn nested_enum_narrowing_scans_unchanged_fields_including_edges() {
    let source = "enums:
  Status: {open: true, values: [ready, paused, unused]}
components:
  Item:
    target: any
    fields: {states: {type: 'optional(list(optional(Status)))'}}";
    let states = |name: &str| {
        Value::Map(Fields::from([(
            "states".into(),
            Value::List(vec![Value::Null, Value::Str(name.into())]),
        )]))
    };
    let f = Fixture::with_items(source, Some(states("ready")), Some(states("paused")));
    for target in [
        source.replace("unused", "unused, extra"),
        source.replace("true", "false"),
    ] {
        assert!(!f.upgrade(&target).unwrap().effects.scan_required);
    }
    let checked = f.upgrade(&source.replace(", unused", "")).unwrap();
    assert!(checked.effects.scan_required && checked.patches.is_empty() && !checked.rebuild);
    assert_eq!(
        (checked.effects.nodes_scanned, checked.effects.edges_scanned),
        (2, 1)
    );

    let narrowed = source.replace(", paused", "");
    assert_eq!(
        f.upgrade(&narrowed).unwrap_err().code,
        ErrorCode::SchemaInvalid
    );
    // Explicit transforms also have to produce values valid in the target table.
    let copying = format!(
        "{narrowed}
migrations:
  - id: copy
    from: 1
    to: 2
    steps:
      - {{op: transform_component, component: Item, fields: {{states: old.states}}}}"
    );
    assert_eq!(
        f.upgrade(&copying).unwrap_err().code,
        ErrorCode::SchemaInvalid
    );
}

#[test]
fn evolution_resolves_local_enum_params_and_defaults_before_scanning() {
    let docs = [doc(
        2,
        "enums:
  Status: {values: [ready, paused]}
components:
  Item:
    target: any
    fields: {label: {type: str}, units: {type: int}, state: {type: Status}}
  Note:
    target: any
    fields: {state: {type: Status}, initial: {type: Status, default: ready}}
migrations:
  - id: convert
    from: 1
    to: 2
    params: {state: {type: Status, default: ready}}
    steps:
      - op: transform_component
        component: Item
        fields: {label: old.label, units: old.units, state: params.state}
installation:
  params: {state: {type: Status}}
  steps:
    - op: attach_component
      target: any
      component: Note
      select: 'has(self, Item)'
      fields: {state: params.state}",
    )];
    let mut options = Options {
        installation: vec![InstallationChoice {
            id: "test.pkg".into(),
            mode: InstallationMode::Matching,
            params: BTreeMap::from([("state".into(), Scalar::Str("paused".into()))]),
            entities: vec![],
        }],
        ..Default::default()
    };
    let f = Fixture::new(SOURCE, Some(2));
    let result = f.prepare(&docs, &options, &token()).unwrap();
    assert_eq!(result.patches.len(), 4);
    for patch in result.patches {
        let PatchOp::SetComponent {
            comp,
            value: Value::Map(fields),
            ..
        } = patch
        else {
            panic!()
        };
        if comp == f.before.comp_by_name["test.pkg.Item"] {
            assert_eq!(fields["state"], Value::Str("ready".into()));
        } else {
            assert_eq!(fields["state"], Value::Str("paused".into()));
            assert_eq!(fields["initial"], Value::Str("ready".into()));
        }
    }
    // No matching instances: invalid parameters must still fail during planning.
    let empty = Fixture::new(SOURCE, None);
    for bad in [Scalar::Str("unknown".into()), Scalar::Bool(true)] {
        let params = BTreeMap::from([("state".into(), bad)]);
        options.migration_params.insert(
            "test.pkg".into(),
            BTreeMap::from([("convert".into(), params.clone())]),
        );
        assert_eq!(
            empty.prepare(&docs, &options, &token()).unwrap_err().code,
            ErrorCode::SchemaInvalid
        );
        options.migration_params.clear();
        let valid = std::mem::replace(&mut options.installation[0].params, params);
        assert_eq!(
            empty.prepare(&docs, &options, &token()).unwrap_err().code,
            ErrorCode::SchemaInvalid
        );
        options.installation[0].params = valid;
    }
}

#[test]
fn automatic_backfill_preserves_values_and_rejects_bad_instances() {
    let f = Fixture::new(SOURCE, Some(2));
    let target = SOURCE.replace("default: 2", "default: 9").replace(
        "fields: {",
        "fields: {added: {type: optional(str), default: null}, ",
    );
    let result = f.upgrade(&target).unwrap();
    assert_eq!(
        (
            result.effects.nodes_scanned,
            result.effects.edges_scanned,
            result.effects.instances_changed
        ),
        (2, 1, 2)
    );
    for (patch, n) in result.patches.iter().zip([2, 1]) {
        let PatchOp::SetComponent {
            value: Value::Map(fields),
            ..
        } = patch
        else {
            panic!()
        };
        assert_eq!(fields["units"], Value::Int(n));
        assert_eq!(fields["added"], Value::Null);
    }
    let missing = target.replace(", default: null", "");
    assert_eq!(
        f.upgrade(&missing).unwrap_err().code,
        ErrorCode::SchemaInvalid
    );
    let empty = Fixture::new(SOURCE, None).upgrade(&missing).unwrap();
    assert!(empty.effects.scan_required && empty.patches.is_empty());
    assert!(f.upgrade(&SOURCE.replace("default: 2", "min: 2")).is_err());
    assert!(f.upgrade(&SOURCE.replace("label:", "title:")).is_err());
    assert!(f
        .upgrade(&SOURCE.replace("target: any", "target: any\n    edge_index: true"))
        .is_err());
}

const INSTALL: &str = "format: meanwhile.blueprint/2
pack: {id: addition, version: 1}
requires: [{id: test.pkg, version: 1}]
components:
  Note:
    target: any
    edge_index: true
    requires: [test.pkg.Item]
    fields: {score: {type: int, min: 0}, active: {type: bool, default: true}}
indexes:
  rank: {target: Note, where: 'active == true', order_by: [score, entity_id]}
installation:
  params: {score: {type: int, min: 0, default: 4}}
  steps:
    - op: attach_component
      target: any
      component: Note
      select: 'has(self, test.pkg.Item) and not has(self, Note)'
      fields: {score: params.score}";

#[test]
fn independent_indexes_skip_scan_and_opt_in_attachments_use_target_values() {
    let f = Fixture::new(SOURCE, Some(2));
    let docs = [BlueprintDoc::from_yaml(INSTALL).unwrap(), doc(1, SOURCE)];
    let mut opts = Options::default();
    let result = f.prepare(&docs, &opts, &token()).unwrap();
    assert!(!result.effects.scan_required && result.patches.is_empty() && !result.rebuild);
    opts.installation.push(InstallationChoice {
        id: "addition".into(),
        mode: InstallationMode::Matching,
        params: BTreeMap::new(),
        entities: vec![],
    });
    let result = f.prepare(&docs, &opts, &token()).unwrap();
    assert_eq!(result.patches.len(), 2);
    assert_eq!(result.rows.len(), 2);
    assert_eq!(result.effects.indexes_rebuilt, ["addition.rank"]);
    let counts = &result.effects.installation_steps["addition.Note"];
    assert_eq!(
        (counts.matched, counts.attached, counts.not_matched),
        (2, 2, 1)
    );
    for row in result.rows {
        let Value::Map(fields) = row.payload else {
            panic!()
        };
        assert_eq!(fields["key"], Value::List(vec![Value::Int(4)]));
    }
    opts.installation[0].mode = InstallationMode::Selected;
    opts.installation[0].entities.push(Selection {
        scope: ScopeId("s".into()),
        id: "loop".into(),
        kind: EntityKind::Edge,
        generation: 3,
    });
    assert_eq!(f.prepare(&docs, &opts, &token()).unwrap().patches.len(), 1);
    opts.installation[0].entities[0].generation = 2;
    assert_eq!(
        f.prepare(&docs, &opts, &token()).unwrap_err().code,
        ErrorCode::VersionConflict
    );
    opts.installation[0].entities[0].generation = 7;
    opts.installation[0].entities[0].kind = EntityKind::Node;
    assert_eq!(
        f.prepare(&docs, &opts, &token()).unwrap_err().code,
        ErrorCode::GuardRejected
    );
    opts.installation[0].entities[0].id = "missing".into();
    assert_eq!(
        f.prepare(&docs, &opts, &token()).unwrap_err().code,
        ErrorCode::NotFound
    );
}

#[test]
fn prerequisites_apply_to_all_instances_and_initialization_never_overwrites() {
    let f = Fixture::new(SOURCE, Some(2));
    let target = format!(
        "{}\n  Extra: {{target: any}}",
        SOURCE.replace("target: any", "target: any\n    requires: [Extra]")
    );
    assert_eq!(
        f.upgrade(&target).unwrap_err().code,
        ErrorCode::SchemaInvalid
    );
    let initialized = format!(
        "{target}\ninstallation:
  steps:
    - {{op: attach_component, target: any, component: Extra, select: 'has(self, Item)'}}
    - op: attach_component
      target: any
      component: Item
      select: 'has(self, Item)'
      fields: {{label: '\"replacement\"', units: '99'}}"
    );
    let options = Options {
        installation: vec![InstallationChoice {
            id: "test.pkg".into(),
            mode: InstallationMode::Matching,
            params: BTreeMap::new(),
            entities: vec![],
        }],
        ..Options::default()
    };
    let result = f
        .prepare(&[doc(2, &initialized)], &options, &token())
        .unwrap();
    assert_eq!(
        result.effects.installation_steps["test.pkg.Item"].already_present,
        2
    );
    assert_eq!(
        result.effects.installation_steps["test.pkg.Extra"].attached,
        2
    );
    assert_eq!(result.patches.len(), 2);
    assert!(result.patches.iter().all(
        |patch| matches!(patch, PatchOp::SetComponent {value:Value::Map(m), ..} if m.is_empty())
    ));
}

#[test]
fn dangling_references_block_a_scanned_transition() {
    let body = SOURCE.replace("type: str", "type: ref(node)");
    let f = Fixture::new(&body, None);
    let scope = ScopeId("s".into());
    let reference = Value::Ref(EntityRef::Persistent {
        scope: scope.clone(),
        id: EntityId::Node(NodeId("gone".into())),
    });
    let patch = PatchOp::SetComponent {
        scope,
        entity: EntityId::Node(NodeId("isolated".into())),
        comp: f.before.comp_by_name["test.pkg.Item"],
        value: Value::Map(Fields::from([
            ("label".into(), reference),
            ("units".into(), Value::Int(2)),
        ])),
    };
    f.db.commit(
        "main",
        f.snapshot.revision(),
        ScopedChangeSet {
            patches: vec![patch],
            outbox: vec![],
        },
        Receipt {
            request_id: "dangling".into(),
            request_digest: Hash32([2; 32]),
            revision: f.snapshot.revision(),
            payload: Value::Null,
        },
    )
    .unwrap();
    let current = f.db.open_snapshot("main", None).unwrap();
    let docs = [doc(2, &body.replace("default: 2", "min: 1"))];
    let after = compile_inherited(&docs, &f.before.comp_by_name).unwrap();
    assert_eq!(
        prepare(
            current.as_ref(),
            &f.before,
            &after,
            &docs,
            &token(),
            &Options::default()
        )
        .unwrap_err()
        .code,
        ErrorCode::NotFound
    );
}

#[test]
fn store_publishes_transforms_and_attachments_with_all_target_indexes() {
    let f = Fixture::new(SOURCE, Some(2));
    let docs = [
        BlueprintDoc::from_yaml(&INSTALL.replace("test.pkg, version: 1", "test.pkg, version: 2"))
            .unwrap(),
        doc(2, TRANSFORM),
    ];
    let after = compile_inherited(&docs, &f.before.comp_by_name).unwrap();
    let mut options = factor(Scalar::Int(2));
    options.installation.push(InstallationChoice {
        id: "addition".into(),
        mode: InstallationMode::Matching,
        params: BTreeMap::new(),
        entities: vec![],
    });
    let prepared = f.prepare(&docs, &options, &token()).unwrap();
    assert_eq!(prepared.effects.instances_changed, 4);
    let rev =
        f.db.evolve(BlueprintChange {
            branch: "main",
            expected: f.snapshot.revision(),
            source: f.snapshot.blueprint_lock().unwrap().id(),
            packs: &after,
            lock: lock(&docs, &after, f.snapshot.blueprint_lock()),
            patches: prepared.patches,
            rows: prepared.rows,
            rebuild: prepared.rebuild,
            undo: false,
            preview: false,
            receipt: Receipt {
                request_id: "evolve".into(),
                request_digest: Hash32([1; 32]),
                revision: f.snapshot.revision(),
                payload: Value::Null,
            },
        })
        .unwrap();
    let current = f.db.open_snapshot("main", Some(rev)).unwrap();
    let scope = ScopeId("s".into());
    let rank = current
        .read_ordered_entries(&scope, "addition.rank", &[Value::Int(4)])
        .unwrap();
    assert_eq!(rank.len(), 2);
    let ordered = current
        .read_ordered_entries(&scope, "test.pkg.order", &[])
        .unwrap();
    assert_eq!(ordered.len(), 1);
    assert_eq!(ordered[0].sort_key, [Value::Int(7)]);
    let documents = current
        .read_search_documents(&scope, "test.pkg.text")
        .unwrap();
    assert_eq!(documents.len(), 2);
    assert!(documents.iter().all(|(_, text)| text == "red ink"));
    let note = after.comp_by_name["addition.Note"];
    for direction in [Direction::Outgoing, Direction::Incoming] {
        let (edges, more) = current
            .scan_adj(&scope, &NodeId("loop".into()), direction, Some(note), 0)
            .unwrap();
        assert!(!more && edges.len() == 1 && edges[0].comp_bitset.contains(note));
        assert_eq!(edges[0].generation, Generation(3));
    }
    assert!(f.db.outbox().is_empty());
    assert_eq!(
        f.snapshot
            .read_edge(&scope, &EdgeId("loop".into()))
            .unwrap()
            .unwrap()
            .components
            .len(),
        1
    );
}
