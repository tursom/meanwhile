use super::*;

#[test]
fn endpoint_only_replaces_unplanned_drafts() {
    let stop = |until| Interruption {
        from: 80,
        until,
        reason: "decision".into(),
    };
    assert_eq!(
        stop(81).replacement(false).unwrap(),
        Some((1, "decision".into()))
    );
    assert_eq!(
        stop(80).replacement(false).unwrap(),
        Some((0, "decision".into()))
    );
    assert_eq!(stop(81).replacement(true).unwrap(), None);
    assert!(stop(79).replacement(false).is_err());
}

#[test]
fn clock_initialization_uses_the_actual_interval_once() {
    let mut input = Clock {
        elapsed: 100,
        minutes: 2,
        day: 3,
        weekday: Some("日".into()),
        clock: None,
        start_clock: Some("23:59".into()),
    };
    let patch = input.tick().unwrap();
    assert_eq!((patch.elapsed_minutes, patch.day), (102, 4));
    assert_eq!(patch.clock.as_deref(), Some("00:01"));
    assert_eq!(patch.weekday.as_deref(), Some("一"));
    assert!(patch.clear_occasion);
    input.clock = patch.clock;
    assert!(input.tick().is_err());
    input.start_clock = None;
    assert!(!input.tick().unwrap().clear_occasion);
}

#[test]
fn either_manual_or_computed_claims_block_rule_writes() {
    for mask in 0..8 {
        let write = RuleWrite {
            owner: "node:test".into(),
            field: "level".into(),
            computed: mask & 1 != 0,
            replaced: mask & 2 != 0,
            edited: mask & 4 != 0,
        };
        assert_eq!(write.check().is_ok(), mask == 0);
    }
}
