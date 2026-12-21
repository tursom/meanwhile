// Run the same MW fixture as both a specification and a real suspended write.
// Included in all three isolated slice backends. Never reuse the model's store.
use super::*;

const SOURCE: &str =
    include_str!("../../../../../../docs/v2/examples/verification/self/lifecycle.mw");
const REQUESTS: [&str; 2] = ["first", "second"];

fn world() -> Case {
    let c = Case::from_docs(&[parse_mw(SOURCE)], vec![]);
    let seed = c.batch("init", vec![call("self.lifecycle.Initialize", [])]);
    assert!(matches!(
        c.apply(seed),
        ApplyOutcome::Committed {
            revision: Revision(1),
            ..
        }
    ));
    c
}

fn write(c: &Case, branch: &str, id: &str, delta: i64, preview: bool) -> ApplyRequest {
    let mut req = c.batch(
        id,
        vec![call(
            "self.lifecycle.Add",
            [("item", node("counter")), ("delta", Int(delta))],
        )],
    );
    req.branch = branch.into();
    req.expected_rev = c.store.open_snapshot(branch, None).unwrap().revision();
    req.batch.preview = preview;
    req
}

fn suspend(c: &Case, req: &ApplyRequest, staged: i64) -> ResumeRequest {
    let ApplyOutcome::Suspended {
        continuation,
        barriers,
        ..
    } = c.apply(req.clone())
    else {
        panic!("expected a new continuation for {}", req.batch.request_id);
    };
    let [barrier] = barriers.as_slice() else {
        panic!("expected one barrier")
    };
    assert_eq!(barrier.input_slice, map([("staged", Int(staged))]));
    assert_eq!(
        c.rt.continuation_position(&continuation).unwrap(),
        (req.branch.clone(), req.expected_rev)
    );
    assert!(c
        .store
        .get_receipt(&req.batch.request_id)
        .unwrap()
        .is_none());
    ResumeRequest {
        token: req.token.clone(),
        continuation,
        payload: ResumePayload::BarrierReplies {
            replies: [(barrier.task_id.clone(), Bool(true))].into(),
        },
    }
}

fn finish(c: &Case, req: &ApplyRequest, staged: i64, revision: u64) {
    let reply = suspend(c, req, staged);
    assert!(
        matches!(c.rt.resume_apply(&c.store, &c.packs, reply).unwrap(),
        ApplyOutcome::Committed { revision: r, replayed: false, .. } if r == Revision(revision))
    );
}

fn snapshot_value(c: &Case, snapshot: &dyn Snapshot) -> i64 {
    let counter = snapshot
        .read_node(&scope(), &NodeId("counter".into()))
        .unwrap()
        .unwrap();
    let Value::Map(fields) = &counter.components[&c.id("self.lifecycle.Counter")] else {
        panic!()
    };
    let Int(value) = fields["value"] else {
        panic!()
    };
    value
}

fn check_snapshot(
    c: &Case,
    branch: &str,
    at: Option<Revision>,
    rev: u64,
    value: i64,
    inbox: usize,
) {
    let snap = c.store.open_snapshot(branch, at).unwrap();
    assert_eq!(snap.revision(), Revision(rev));
    assert_eq!(snapshot_value(c, snap.as_ref()), value);
    assert_eq!(snap.read_inbox(&scope(), 0, 10).unwrap().len(), inbox);
    let mut read = query("self.lifecycle.Read", [("item", node("counter"))]);
    read.branch = branch.into();
    read.at = at;
    read.token.purpose = Purpose::UserQuery;
    let QueryOutcome::Done {
        revision,
        complete: true,
        degraded: None,
        data,
        ..
    } = c.query(read)
    else {
        panic!()
    };
    assert_eq!(
        (revision, data),
        (Revision(rev), List(vec![map([("value", Int(value))])]))
    );
}

fn model_step(
    model: &Case,
    name: &str,
    action: &str,
    preview: Option<bool>,
) -> BTreeMap<String, Value> {
    let mut cmd = call(
        &format!("self.lifecycle.{action}"),
        [("request", node(name))],
    );
    if let Some(flag) = preview {
        cmd.args.insert("preview".into(), Bool(flag));
    }
    let key = format!("{action}-{name}");
    assert!(matches!(
        model.apply(model.batch(&key, vec![cmd])),
        ApplyOutcome::Committed {
            replayed: false,
            ..
        }
    ));
    let List(mut rows) = model.data(query("self.lifecycle.Observe", [("request", node(name))]))
    else {
        panic!()
    };
    let Value::Map(fields) = rows.pop().unwrap() else {
        panic!()
    };
    fields
}

fn number(fields: &BTreeMap<String, Value>, key: &str) -> i64 {
    let Int(value) = fields[key] else {
        panic!("expected integer {key}")
    };
    value
}

fn compare(c: &Case, name: &str, expected: &BTreeMap<String, Value>) {
    let rev = number(expected, "version") as u64;
    let receipt = number(expected, "receipt") as u64;
    check_snapshot(
        c,
        "main",
        None,
        rev,
        number(expected, "value"),
        (rev - 1) as usize,
    );
    assert_eq!(
        c.store.get_receipt(name).unwrap().map(|r| r.revision),
        (receipt != 0).then_some(Revision(receipt))
    );
    // This model has one branch, no index rows, and one notification per write.
    let log = c.store.read_outbox(0, 10).unwrap();
    assert_eq!(log.len(), (rev - 1) as usize);
    for (i, row) in log.iter().enumerate() {
        assert_eq!(row.kind, "delivery_notify");
        assert_eq!(row.revision, Revision(i as u64 + 2));
    }
}

#[test]
fn schedules() {
    // Every ordering of Begin(A), Resolve(A), Begin(B), Resolve(B) that
    // preserves per-request order, crossed with both preview bits.
    let mut outcomes = BTreeMap::new();
    for order in [
        [0, 0, 1, 1],
        [0, 1, 0, 1],
        [0, 1, 1, 0],
        [1, 0, 0, 1],
        [1, 0, 1, 0],
        [1, 1, 0, 0],
    ] {
        for previews in [[false, false], [false, true], [true, false], [true, true]] {
            let model = world();
            let c = world();
            let mut waiting: [Option<(ApplyRequest, ResumeRequest)>; 2] = [None, None];
            let mut published = Vec::new();
            for i in order {
                let name = REQUESTS[i];
                if let Some((req, reply)) = waiting[i].take() {
                    let fields = model_step(&model, name, "Resolve", None);
                    let result = c.rt.resume_apply(&c.store, &c.packs, reply.clone());
                    let Value::Str(phase) = &fields["phase"] else {
                        panic!()
                    };
                    *outcomes.entry(phase.clone()).or_insert(0) += 1;
                    match phase.as_str() {
                        "conflict" => {
                            assert_eq!(result.unwrap_err().code, ErrorCode::VersionConflict)
                        }
                        "previewed" | "committed" => {
                            let ApplyOutcome::Committed {
                                revision,
                                deliveries,
                                replayed: false,
                                view_version,
                                view_data,
                            } = result.unwrap()
                            else {
                                panic!()
                            };
                            assert_eq!(revision.0 as i64, number(&fields, "version"));
                            assert_eq!(deliveries.len(), 1);
                            assert_eq!(
                                deliveries[0].payload,
                                map([("value", fields["staged"].clone())])
                            );
                            if phase == "committed" {
                                published.push((
                                    name,
                                    req,
                                    revision,
                                    deliveries,
                                    view_version,
                                    view_data,
                                ));
                            }
                        }
                        other => panic!("unexpected modeled phase {other}"),
                    }
                    assert_eq!(
                        c.rt.resume_apply(&c.store, &c.packs, reply)
                            .unwrap_err()
                            .code,
                        ErrorCode::InvalidContinuation
                    );
                    compare(&c, name, &fields);
                } else {
                    let fields = model_step(&model, name, "Begin", Some(previews[i]));
                    let req = write(&c, "main", name, [2, 5][i], previews[i]);
                    let reply = suspend(&c, &req, number(&fields, "staged"));
                    waiting[i] = Some((req, reply));
                    compare(&c, name, &fields);
                }
            }
            // Replay the original requests (including stale expected revisions)
            // only after both have finished. Neither head nor inbox may change.
            for (name, req, rev, records, version, data) in published {
                let fields = model_step(&model, name, "Repeat", None);
                let ApplyOutcome::Committed {
                    replayed: true,
                    revision,
                    deliveries,
                    view_version,
                    view_data,
                } = c.apply(req)
                else {
                    panic!("expected a receipt, not a new barrier")
                };
                assert_eq!(
                    (revision, deliveries, view_version, view_data),
                    (rev, records, version, data)
                );
                compare(&c, name, &fields);
            }
        }
    }
    assert_eq!(
        outcomes,
        BTreeMap::from([
            ("committed".into(), 20),
            ("previewed".into(), 20),
            ("conflict".into(), 8)
        ])
    );
}

#[test]
fn concurrent_resume() {
    // Unlike the enumerated schedules, let both real transactions race for
    // the same head. Do not assume which thread or which CAS check wins.
    let c = world();
    let requests = [
        write(&c, "main", "first", 2, false),
        write(&c, "main", "second", 5, false),
    ];
    let replies = [suspend(&c, &requests[0], 2), suspend(&c, &requests[1], 5)];
    let gate = std::sync::Barrier::new(2);
    let results = std::thread::scope(|threads| {
        let handles = replies.map(|reply| {
            let (gate, c) = (&gate, &c);
            threads.spawn(move || {
                gate.wait();
                c.rt.resume_apply(&c.store, &c.packs, reply)
            })
        });
        handles.map(|handle| handle.join().unwrap())
    });
    let mut winner = None;
    for (i, outcome) in results.into_iter().enumerate() {
        match outcome {
            Ok(ApplyOutcome::Committed {
                revision: Revision(2),
                replayed: false,
                ..
            }) => {
                assert!(winner.replace(i).is_none(), "two writes published");
            }
            Err(error) => assert_eq!(error.code, ErrorCode::VersionConflict),
            _ => panic!("unexpected resume outcome"),
        }
    }
    let i = winner.expect("neither write published");
    assert!(c.store.get_receipt(REQUESTS[1 - i]).unwrap().is_none());
    assert!(matches!(
        c.apply(requests[i].clone()),
        ApplyOutcome::Committed {
            replayed: true,
            revision: Revision(2),
            ..
        }
    ));
    check_snapshot(&c, "main", None, 2, [2, 5][i], 1);
    assert_eq!(c.store.read_outbox(0, 10).unwrap().len(), 1);
}

#[test]
fn continuation_identity_and_retry() {
    let c = world();
    let req = write(&c, "main", "repeat", 2, false);
    let reply = suspend(&c, &req, 2);
    let mut wrong = reply.clone();
    wrong.token.principal = "other".into();
    let mut malformed = reply.clone();
    malformed.payload = ResumePayload::BarrierReplies {
        replies: BTreeMap::new(),
    };
    for invalid in [wrong, malformed] {
        assert_eq!(
            c.rt.resume_apply(&c.store, &c.packs, invalid)
                .unwrap_err()
                .code,
            ErrorCode::InvalidContinuation
        );
        assert!(c.rt.continuation_position(&reply.continuation).is_ok());
        check_snapshot(&c, "main", None, 1, 0, 0);
    }
    // A rejected input leaves the ticket intact; corrected input can finish.
    let ApplyOutcome::Committed {
        revision: Revision(2),
        ..
    } = c.rt.resume_apply(&c.store, &c.packs, reply).unwrap()
    else {
        panic!()
    };
    check_snapshot(&c, "main", None, 2, 2, 1);
    // Epoch expiry, unlike a malformed reply, permanently retires the ticket.
    let c = world();
    let reply = suspend(&c, &req, 2);
    let mut expired = reply.clone();
    expired.token.auth_epoch += 1;
    assert_eq!(
        c.rt.resume_apply(&c.store, &c.packs, expired)
            .unwrap_err()
            .code,
        ErrorCode::AuthEpochExpired
    );
    assert_eq!(
        c.rt.resume_apply(&c.store, &c.packs, reply)
            .unwrap_err()
            .code,
        ErrorCode::InvalidContinuation
    );
    check_snapshot(&c, "main", None, 1, 0, 0);
    let mut preview = req.clone();
    preview.batch.preview = true;
    finish(&c, &preview, 2, 1);
    check_snapshot(&c, "main", None, 1, 0, 0);
    finish(&c, &req, 2, 2);
    let mut changed = req.clone();
    changed.batch.commands[0]
        .args
        .insert("delta".into(), Int(7));
    assert_eq!(
        c.rt.apply(&c.store, &c.packs, changed).unwrap_err().code,
        ErrorCode::IdempotencyConflict
    );
    let mut unauthorized = req.clone();
    unauthorized.token.scope_grants.clear();
    assert_eq!(
        c.rt.apply(&c.store, &c.packs, unauthorized)
            .unwrap_err()
            .code,
        ErrorCode::Unauthorized
    );
    check_snapshot(&c, "main", None, 2, 2, 1);
}

#[test]
fn history_and_forks() {
    let c = world();
    finish(&c, &write(&c, "main", "one", 2, false), 2, 2);
    let pinned = c.snapshot();
    let two = write(&c, "main", "two", 5, false);
    finish(&c, &two, 7, 3);
    c.store
        .manage(ManageCommand::CreateBranch {
            name: "side".into(),
            from_branch: "main".into(),
            at: Some(Revision(2)),
        })
        .unwrap();
    check_snapshot(&c, "side", None, 4, 2, 1);
    finish(&c, &write(&c, "side", "other", 11, false), 13, 5);
    check_snapshot(&c, "main", None, 3, 7, 2);
    let undo = |expected| ManageCommand::Undo {
        branch: "main".into(),
        expected_rev: Revision(expected),
    };
    assert_eq!(
        c.store.manage(undo(2)).unwrap_err().code,
        ErrorCode::VersionConflict
    );
    c.store.manage(undo(3)).unwrap();
    check_snapshot(&c, "main", None, 6, 2, 1);
    assert_eq!(pinned.revision(), Revision(2));
    assert_eq!(snapshot_value(&c, pinned.as_ref()), 2);
    drop(pinned);
    let c = reopen(c);
    assert!(matches!(
        c.apply(two),
        ApplyOutcome::Committed {
            replayed: true,
            revision: Revision(3),
            ..
        }
    ));
    check_snapshot(&c, "main", None, 6, 2, 1);
    c.store.manage(undo(6)).unwrap();
    check_snapshot(&c, "main", None, 7, 0, 0);
    // No redo command: only a fresh request may apply the change again.
    finish(&c, &write(&c, "main", "new", 2, false), 2, 8);
    let c = reopen(c);
    check_snapshot(&c, "main", None, 8, 2, 1);
    check_snapshot(&c, "side", None, 5, 13, 2);
    for (rev, value, inbox) in [(1, 0, 0), (2, 2, 1), (3, 7, 2), (6, 2, 1), (7, 0, 0)] {
        check_snapshot(&c, "main", Some(Revision(rev)), rev, value, inbox);
    }
    for (branch, rev) in [("main", 5), ("side", 3), ("side", 8)] {
        assert!(
            matches!(c.store.open_snapshot(branch, Some(Revision(rev))), Err(e) if e.code == ErrorCode::NotFound)
        );
    }
}
