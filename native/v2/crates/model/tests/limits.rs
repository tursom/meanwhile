#![forbid(unsafe_code)]

use meanwhile_model::{BudgetKind::*, BudgetLimit, BudgetMeter, CompBitset, CompTypeId, ErrorCode};

fn limits() -> BudgetLimit {
    BudgetLimit {
        max_vm_ops: 11,
        max_scans: 12,
        max_hops: 13,
        max_frontier: 14,
        max_nodes: 15,
        max_steps: 16,
        max_bytes: 17,
    }
}

#[test]
fn distinct_limits_are_inclusive_and_failed_charges_are_atomic() {
    let mut meter = BudgetMeter::new(limits());
    for (kind, max) in [
        (VmOps, 11),
        (Scans, 12),
        (Nodes, 15),
        (Steps, 16),
        (Bytes, 17),
    ] {
        meter.charge(kind, max - 1).unwrap();
        for amount in [2, u64::MAX] {
            let err = meter.charge(kind, amount).unwrap_err();
            assert_eq!(err.code, ErrorCode::BudgetExceeded);
            assert!(err.message.contains(&format!("{kind:?}")));
            assert_eq!(err.span, None);
        }
        meter.charge(kind, 1).unwrap();
        meter.charge(kind, 0).unwrap();
        assert!(meter.charge(kind, 1).is_err());
    }
    assert_eq!(
        (
            meter.vm_ops,
            meter.scans,
            meter.nodes,
            meter.steps,
            meter.bytes
        ),
        (11, 12, 15, 16, 17)
    );
}

#[test]
fn depth_and_width_are_independent_absolute_peaks() {
    let mut meter = BudgetMeter::new(limits());
    for (kind, max) in [(Hops, 13), (Frontier, 14)] {
        for amount in [0, max, max, 1, max - 1] {
            meter.charge(kind, amount).unwrap();
        }
        for amount in [max + 1, u64::MAX] {
            assert_eq!(
                meter.charge(kind, amount).unwrap_err().code,
                ErrorCode::BudgetExceeded
            );
        }
        meter.charge(kind, max).unwrap();
    }
    assert_eq!(
        (
            meter.vm_ops,
            meter.scans,
            meter.nodes,
            meter.steps,
            meter.bytes
        ),
        (0, 0, 0, 0, 0)
    );
}

#[test]
fn native_counter_overflows_never_wrap_or_saturate() {
    let mut meter = BudgetMeter::new(BudgetLimit {
        max_vm_ops: u64::MAX,
        max_scans: u64::MAX,
        max_hops: u32::MAX,
        max_frontier: u32::MAX,
        max_nodes: u32::MAX,
        max_steps: u32::MAX,
        max_bytes: usize::MAX,
    });
    for (kind, max) in [
        (VmOps, u64::MAX),
        (Scans, u64::MAX),
        (Nodes, u32::MAX.into()),
        (Steps, u32::MAX.into()),
        (Bytes, usize::MAX as u64),
    ] {
        meter.charge(kind, max).unwrap();
        assert_eq!(
            meter.charge(kind, 1).unwrap_err().code,
            ErrorCode::BudgetExceeded
        );
        assert!(meter.charge(kind, 1).is_err());
    }
    for kind in [Hops, Frontier] {
        meter.charge(kind, u32::MAX.into()).unwrap();
        assert!(meter.charge(kind, u64::from(u32::MAX) + 1).is_err());
    }
}

#[test]
fn zero_and_default_limits_are_enforced_for_every_kind() {
    let mut zero = BudgetMeter::new(BudgetLimit {
        max_vm_ops: 0,
        max_scans: 0,
        max_hops: 0,
        max_frontier: 0,
        max_nodes: 0,
        max_steps: 0,
        max_bytes: 0,
    });
    for kind in [VmOps, Scans, Hops, Frontier, Nodes, Steps, Bytes] {
        zero.charge(kind, 0).unwrap();
        assert!(zero.charge(kind, 1).is_err());
        let mut meter = BudgetMeter::new(BudgetLimit::default());
        assert!(meter.charge(kind, u64::MAX).is_err());
        meter.charge(kind, 1).unwrap();
    }
}

#[test]
fn bitset_handles_each_bit_and_reports_overflow_without_aliasing() {
    let mut bits = CompBitset::default();
    assert!(bits.contains_all(bits));
    assert!(!bits.intersects(bits));
    for n in 0..128 {
        let id = CompTypeId(n);
        let mut mask = CompBitset::default();
        assert!(mask.insert(id));
        assert!(!bits.contains(id));
        assert!(!bits.intersects(mask));
        assert!(!bits.contains_all(mask));
        assert!(bits.insert(id));
        assert!(bits.insert(id));
        assert!(bits.contains(id));
        assert!(bits.intersects(mask));
        assert!(bits.contains_all(mask));
    }
    assert_eq!((bits.lo, bits.hi), (u64::MAX, u64::MAX));
    for n in [128, 129, u32::MAX] {
        assert!(!bits.contains(CompTypeId(n)));
        assert!(!bits.insert(CompTypeId(n)));
    }
    assert_eq!((bits.lo, bits.hi), (u64::MAX, u64::MAX));
}
