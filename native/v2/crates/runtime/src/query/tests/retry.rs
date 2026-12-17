use super::*;

#[test]
fn search_retry_preserves_snapshot_and_completeness() {
    let f = Fixture::new(vec![semantic()]);
    let QueryOutcome::NeedsSearch { continuation, .. } = f.start() else {
        panic!()
    };
    for payload in [
        ResumePayload::Overlays { chunks: vec![] },
        ResumePayload::Search {
            chunks: vec![search(2, vec![])],
        },
    ] {
        assert_eq!(
            f.resume(continuation.clone(), payload).unwrap_err().code,
            ErrorCode::InvalidContinuation
        );
    }
    let payload = ResumePayload::Search {
        chunks: vec![search(1, vec![])],
    };
    assert!(done(f.resume(continuation, payload).unwrap(), true).is_empty());
}

#[test]
fn malformed_overlay_does_not_resolve_evidence_or_degrade_retry() {
    let f = Fixture::new(vec![range(3), expand()]);
    let QueryOutcome::NeedsOverlay { continuation, .. } = f.start() else {
        panic!()
    };
    let payload = |batch| ResumePayload::Overlays {
        chunks: vec![
            OverlayChunk::Loaded {
                evidence_ref: "alpha".into(),
                batch,
            },
            OverlayChunk::Loaded {
                evidence_ref: "beta".into(),
                batch: overlay(2, "c"),
            },
        ],
    };
    let mut bad = overlay(1, "a");
    bad.nodes.clear();
    for batch in [overlay(2, "a"), bad] {
        assert_eq!(
            f.resume(continuation.clone(), payload(batch))
                .unwrap_err()
                .code,
            ErrorCode::InvalidContinuation
        );
    }
    let result = f.resume(continuation, payload(overlay(1, "a"))).unwrap();
    assert_eq!(done(result, true).len(), 3);
}
