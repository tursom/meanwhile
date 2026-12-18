use crate::passes;
use meanwhile_blueprint::{BlueprintDoc, CompiledPackSet};
use meanwhile_model::{CompTypeId, Hash32, KernelError};
use std::collections::{BTreeMap, VecDeque};
use std::sync::{Arc, Mutex};

/// Most recently used first. Compilation never holds the cache lock.
pub struct PlanCache {
    capacity: usize,
    plans: Mutex<VecDeque<Arc<CompiledPackSet>>>,
}

impl PlanCache {
    pub fn new(capacity: usize) -> Self {
        Self {
            capacity,
            plans: Mutex::default(),
        }
    }

    pub fn get_or_compile(
        &self,
        docs: &[BlueprintDoc],
    ) -> Result<Arc<CompiledPackSet>, Vec<KernelError>> {
        passes::compile(docs, None, Some(self)).map_err(|error| vec![error])
    }

    pub fn get_or_compile_inherited(
        &self,
        docs: &[BlueprintDoc],
        layout: &BTreeMap<String, CompTypeId>,
    ) -> Result<Arc<CompiledPackSet>, Vec<KernelError>> {
        passes::compile(docs, Some(layout), Some(self)).map_err(|error| vec![error])
    }

    // Double-check on insertion: concurrent misses converge on one shared Arc.
    pub(crate) fn lookup(
        &self,
        key: Hash32,
        insert: Option<Arc<CompiledPackSet>>,
    ) -> Option<Arc<CompiledPackSet>> {
        if self.capacity == 0 {
            return insert;
        }
        let mut plans = self.plans.lock().unwrap_or_else(|p| p.into_inner());
        let plan = plans
            .iter()
            .position(|p| p.pack_digest == key)
            .and_then(|i| plans.remove(i))
            .or(insert)?;
        plans.push_front(plan.clone());
        plans.truncate(self.capacity);
        Some(plan)
    }
}
