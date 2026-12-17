use super::*;
pub(super) fn decisions() -> Case {
    let c = Case::new(&KM);
    assert_eq!(c.packs.pack_order.len(), 3);
    let clause = |name, days, start, end, at| {
        c.put(
            name,
            [
                (
                    "km.api.Clause",
                    map([
                        ("days", Int(days)),
                        ("source", text(name)),
                        ("basis", text("created")),
                    ]),
                ),
                (
                    "std.time_wall.EffectiveInterval",
                    map([("start", Int(start)), ("end", Int(end))]),
                ),
                ("std.time_wall.ObservedAt", map([("at", Int(at))])),
            ],
        )
    };
    c.seed(vec![
        clause("before", 7, 0, 10, 1),
        clause("after", 15, 10, 99, 9),
        clause("disputed", 12, 10, 99, 20),
        c.put(
            "note",
            [(
                "km.api.Summary",
                map([
                    ("title", text("")),
                    ("body", text("复核创建时间和付款时间")),
                ]),
            )],
        ),
        c.edge("verify", "note", "after", "km.api.Verifies", map([])),
    ]);
    let publish = |name, days| {
        call(
            "km.api.Publish",
            [("item", node(name)), ("days", Int(days))],
        )
    };
    c.apply(c.batch(
        "publish",
        vec![
            publish("before", 7),
            publish("after", 15),
            publish("disputed", 12),
            call(
                "km.api.Describe",
                [("item", node("note")), ("title", text("延期后老单也变了"))],
            ),
        ],
    ));
    c
}
#[test]
fn s04_bitemporal_and_s05_parallel_conflict_with_review() {
    let c = decisions();
    let applicable = |created, observed| {
        c.data(query(
            "km.api.Applicable",
            [("created", Int(created)), ("observed", Int(observed))],
        ))
    };
    let row = |days, src| {
        map([
            ("days", Int(days)),
            ("source", text(src)),
            ("basis", text("created")),
        ])
    };
    assert_eq!(applicable(9, 12), List(vec![row(7, "before")]));
    assert_eq!(applicable(10, 12), List(vec![row(15, "after")]));
    assert_eq!(applicable(10, 8), List(vec![]));
    assert_eq!(
        applicable(10, 21),
        List(vec![row(12, "disputed"), row(15, "after")])
    );
    let review = call(
        "km.collab.Review",
        [("left", node("after")), ("right", node("disputed"))],
    );
    let ApplyOutcome::Suspended {
        continuation,
        barriers,
        ..
    } = c.apply(c.batch("review", vec![review]))
    else {
        panic!()
    };
    assert_eq!(
        barriers[0].input_slice,
        map([("left", text("after")), ("right", text("disputed"))])
    );
    let task = barriers[0].task_id.clone();
    let req = ResumeRequest {
        token: token(),
        continuation,
        payload: ResumePayload::BarrierReplies {
            replies: BTreeMap::from([(task.clone(), text("requires clarification"))]),
        },
    };
    c.rt.resume_apply(&c.store, &c.packs, req).unwrap();
    assert_eq!(
        c.snapshot()
            .read_audit(&format!("barriers/{task}/reply"))
            .unwrap(),
        Some(text("requires clarification"))
    );
}
