use super::*;
fn room() -> Case {
    let c = Case::new(&RPG);
    c.seed(vec![
        c.put("inside", []),
        c.put("anna", []),
        c.edge(
            "door",
            "inside",
            "anna",
            "std.spatial.Passage",
            map([("open", Bool(true))]),
        ),
    ]);
    c
}
fn say() -> CommandCall {
    call(
        "std.speech.Say",
        [("source", node("inside")), ("text", text("hello"))],
    )
}
fn close() -> CommandCall {
    call("std.spatial.Close", [("door", Ref(edge_ref("door")))])
}
#[test]
fn projection_uses_occurrence_topology_and_atomic_receipts() {
    for (commands, heard) in [(vec![say(), close()], true), (vec![close(), say()], false)] {
        let c = room();
        let mut req = c.batch("seq", commands);
        req.batch.preview = true;
        assert!(matches!(
            c.apply(req.clone()),
            ApplyOutcome::Committed {
                revision: Revision(1),
                ..
            }
        ));
        assert!(c.store.get_receipt("seq").unwrap().is_none());
        assert!(c.snapshot().read_inbox(&scope(), 0, 8).unwrap().is_empty());
        req.batch.preview = false;
        let ApplyOutcome::Committed {
            deliveries,
            view_version,
            replayed: false,
            ..
        } = c.apply(req.clone())
        else {
            panic!()
        };
        assert_eq!(deliveries.len(), usize::from(heard));
        assert_eq!(deliveries, c.snapshot().read_inbox(&scope(), 0, 8).unwrap());
        if heard {
            assert_eq!(deliveries[0].at_seq, Seq(1));
            assert_eq!(
                deliveries[0].payload,
                map([("recipient", node("anna")), ("text", text("hello"))])
            );
        }
        let ApplyOutcome::Committed {
            deliveries: again,
            replayed: true,
            view_version: version,
            ..
        } = c.apply(req.clone())
        else {
            panic!()
        };
        assert_eq!((deliveries, view_version), (again, version));
        req.batch.commands.push(say());
        assert_eq!(
            c.rt.apply(&c.store, &c.packs, req).unwrap_err().code,
            ErrorCode::IdempotencyConflict
        );
    }
}
#[test]
fn conflicting_claims_rollback_the_entire_batch() {
    let c = room();
    let req = c.batch("conflict", vec![say(), close(), close()]);
    assert_eq!(
        c.rt.apply(&c.store, &c.packs, req).unwrap_err().code,
        ErrorCode::ClaimConflict
    );
    assert_eq!(c.snapshot().revision(), Revision(1));
    assert!(c.store.read_outbox(0, 1).unwrap().is_empty());
}
fn checkpoint() -> Case {
    let c = Case::new(&RPG);
    c.seed(vec![
        c.put(
            "t",
            [(
                "std.time_stepped.SteppedClock",
                map([("now", Int(0)), ("unit", text("minute"))]),
            )],
        ),
        c.put("first", []),
        c.put("second", []),
    ]);
    let schedule = |at, item| {
        call(
            "std.time_stepped.Schedule",
            [("at", Int(at)), ("clock", node("t")), ("item", node(item))],
        )
    };
    c.apply(c.batch(
        "schedule",
        vec![schedule(7, "second"), schedule(3, "first")],
    ));
    c
}
fn advance() -> CommandCall {
    call(
        "std.time_stepped.Advance",
        [("clock", node("t")), ("delta", Int(10))],
    )
}
#[test]
fn same_batch_schedule_supersedes_old_index_key_before_commit() {
    let c = checkpoint();
    let reschedule = call(
        "std.time_stepped.Schedule",
        [
            ("at", Int(5)),
            ("clock", node("t")),
            ("item", node("first")),
        ],
    );
    let ApplyOutcome::Suspended { barriers, .. } =
        c.apply(c.batch("replace", vec![reschedule, advance()]))
    else {
        panic!()
    };
    assert_eq!(barriers[0].input_slice, map([("at", Int(5))]));
    let entries = c
        .snapshot()
        .read_ordered_entries(&scope(), "std.time_stepped.stepped_due", &[node("t")])
        .unwrap();
    assert_eq!(entries[0].sort_key[1], Int(3));
}
fn answer(continuation: ContinuationToken, task_id: String) -> ResumeRequest {
    ResumeRequest {
        token: token(),
        continuation,
        payload: ResumePayload::BarrierReplies {
            replies: BTreeMap::from([(task_id, Bool(true))]),
        },
    }
}
#[test]
fn step_loop_freezes_at_each_checkpoint_without_publishing() {
    let c = checkpoint();
    let now = || c.data(query("std.time_stepped.Clock", [("clock", node("t"))]));
    let mut outcome = c.apply(c.batch("advance", vec![advance()]));
    for at in [3, 7] {
        let ApplyOutcome::Suspended {
            continuation,
            barriers,
            ..
        } = outcome
        else {
            panic!("barrier missing")
        };
        assert_eq!(barriers[0].input_slice, map([("at", Int(at))]));
        assert_eq!(now(), List(vec![map([("now", Int(0))])]));
        assert!(c.store.get_receipt("advance").unwrap().is_none());
        let reply = answer(continuation, barriers[0].task_id.clone());
        outcome =
            c.rt.resume_apply(&c.store, &c.packs, reply.clone())
                .unwrap();
        assert_eq!(
            c.rt.resume_apply(&c.store, &c.packs, reply)
                .unwrap_err()
                .code,
            ErrorCode::InvalidContinuation
        );
    }
    assert!(matches!(
        outcome,
        ApplyOutcome::Committed {
            revision: Revision(3),
            ..
        }
    ));
    assert_eq!(now(), List(vec![map([("now", Int(10))])]));
}
#[test]
fn suspended_transaction_does_not_lock_branch_or_overwrite_a_concurrent_commit() {
    let c = checkpoint();
    let ApplyOutcome::Suspended {
        continuation,
        barriers,
        ..
    } = c.apply(c.batch("hold", vec![advance()]))
    else {
        panic!()
    };
    c.seed(vec![c.put("concurrent", [])]);
    let reply = answer(continuation, barriers[0].task_id.clone());
    assert_eq!(
        c.rt.resume_apply(&c.store, &c.packs, reply)
            .unwrap_err()
            .code,
        ErrorCode::VersionConflict
    );
}
