use crate::{ErrorCode, KernelError};
use serde::{Deserialize, Serialize};

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum BudgetKind {
    VmOps,
    Scans,
    Hops,
    Frontier,
    Nodes,
    Steps,
    Bytes,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct BudgetLimit {
    pub max_vm_ops: u64,
    pub max_scans: u64,
    pub max_hops: u32,
    pub max_frontier: u32,
    pub max_nodes: u32,
    pub max_steps: u32,
    pub max_bytes: usize,
}

impl Default for BudgetLimit {
    fn default() -> Self {
        Self {
            max_vm_ops: 10_000_000,
            max_scans: 1_000_000,
            max_hops: 128,
            max_frontier: 100_000,
            max_nodes: 1_000_000,
            max_steps: 10_000,
            max_bytes: 64 * 1024 * 1024,
        }
    }
}

#[derive(Clone, Debug)]
pub struct BudgetMeter {
    pub limit: BudgetLimit,
    pub vm_ops: u64,
    pub scans: u64,
    pub nodes: u32,
    pub steps: u32,
    pub bytes: usize,
}

impl BudgetMeter {
    pub fn new(limit: BudgetLimit) -> Self {
        Self {
            limit,
            vm_ops: 0,
            scans: 0,
            nodes: 0,
            steps: 0,
            bytes: 0,
        }
    }

    /// Hops and Frontier take the current absolute depth and width. All other
    /// amounts accumulate. On error the meter retains its last accepted state.
    pub fn charge(&mut self, kind: BudgetKind, amount: u64) -> Result<(), KernelError> {
        let charge = |used: u64, limit: u64| {
            used.checked_add(amount)
                .filter(|&v| v <= limit)
                .ok_or_else(|| {
                    KernelError::new(
                        ErrorCode::BudgetExceeded,
                        format!("{kind:?} limit {limit} exceeded"),
                    )
                })
        };
        let limit = self.limit;
        match kind {
            BudgetKind::VmOps => self.vm_ops = charge(self.vm_ops, limit.max_vm_ops)?,
            BudgetKind::Scans => self.scans = charge(self.scans, limit.max_scans)?,
            BudgetKind::Hops => {
                charge(0, limit.max_hops.into())?;
            }
            BudgetKind::Frontier => {
                charge(0, limit.max_frontier.into())?;
            }
            BudgetKind::Nodes => {
                self.nodes = charge(self.nodes.into(), limit.max_nodes.into())? as u32
            }
            BudgetKind::Steps => {
                self.steps = charge(self.steps.into(), limit.max_steps.into())? as u32
            }
            BudgetKind::Bytes => {
                self.bytes = charge(self.bytes as u64, limit.max_bytes as u64)? as usize
            }
        }
        Ok(())
    }
}
