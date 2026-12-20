//! Explicit-state search shared by the native authoring tool and the legacy
//! withdrawal regression. Kept outside the Runtime library and its ABI.
mod world;

use meanwhile_blueprint::CompiledPackSet;
use meanwhile_model::*;
use meanwhile_runtime::CommandCall;
use serde::Serialize;
use std::collections::{BTreeMap, BTreeSet, VecDeque};
use std::sync::Arc;
pub(crate) use world::{scope, World};

pub(crate) type Graph = BTreeMap<EntityRef, BTreeMap<CompTypeId, Value>>;
pub(crate) type Step = (ActionPerm, CommandCall);
pub(crate) type Args = BTreeMap<String, Value>;

// Component values alone do not identify a graph: the same edge ID may be
// created with different endpoints on different branches.
#[derive(PartialEq, Eq, PartialOrd, Ord, Default)]
pub(crate) struct State {
    pub graph: Graph,
    endpoints: BTreeMap<EdgeId, (NodeId, NodeId)>,
}

pub(crate) trait Model {
    type Finding: PartialEq;
    fn seed(&self) -> Option<Step>;
    fn inspect(
        &self,
        world: &World,
        graph: &Graph,
        report: &mut Report<Self::Finding>,
    ) -> Result<Vec<Self::Finding>, String>;
    fn candidates<'a>(&'a self, graph: &'a Graph) -> Box<dyn Iterator<Item = Step> + 'a>;
    fn committed(&self, _step: &Step) -> Result<(), String> {
        Ok(())
    }
}

#[derive(Serialize, Debug)]
pub(crate) struct Report<F> {
    pub status: &'static str,
    pub reason: Option<String>,
    pub pack_digest: String,
    pub complete: bool,
    pub states: usize,
    pub checked: usize,
    pub committed: usize,
    pub rejected: usize,
    pub bindings: BTreeMap<String, usize>,
    pub empty_bindings: Vec<String>,
    pub reached: BTreeSet<String>,
    pub uncovered: BTreeSet<String>,
    pub findings: Vec<F>,
    pub path: Vec<Step>,
    pub replayed: bool,
    #[serde(skip_serializing_if = "BTreeMap::is_empty")]
    pub candidates: BTreeMap<String, usize>,
}

impl<F> Default for Report<F> {
    fn default() -> Self {
        Self {
            status: "INCONCLUSIVE",
            reason: None,
            pack_digest: String::new(),
            complete: false,
            states: 0,
            checked: 0,
            committed: 0,
            rejected: 0,
            bindings: BTreeMap::new(),
            empty_bindings: vec![],
            reached: BTreeSet::new(),
            uncovered: BTreeSet::new(),
            findings: vec![],
            path: vec![],
            replayed: false,
            candidates: BTreeMap::new(),
        }
    }
}

pub(crate) fn run<M: Model>(
    plan: &Arc<CompiledPackSet>,
    model: &M,
    mut report: Report<M::Finding>,
    max_states: usize,
    max_transitions: usize,
) -> Report<M::Finding> {
    report.pack_digest = plan
        .pack_digest
        .0
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect();
    let result = explore(plan, model, &mut report, max_states, max_transitions);
    report.empty_bindings = report
        .bindings
        .iter()
        .filter(|(_, n)| **n == 0)
        .map(|(id, _)| id.clone())
        .collect();
    report.status = match result {
        Err(reason) => {
            report.reason = Some(reason);
            "INCONCLUSIVE"
        }
        Ok(()) if report.replayed => "FAIL",
        Ok(())
            if report.complete
                && report.empty_bindings.is_empty()
                && report.uncovered.is_empty()
                && !report.candidates.values().any(|n| *n == 0) =>
        {
            "PASS"
        }
        Ok(()) => {
            report.reason = Some("coverage incomplete".into());
            "INCONCLUSIVE"
        }
    };
    report
}

// History, time, random choices, receipt reuse and consumption of deliveries
// are not supported. Reconstruct each branch in a fresh store, never by clone.
fn explore<M: Model>(
    plan: &Arc<CompiledPackSet>,
    model: &M,
    report: &mut Report<M::Finding>,
    max_states: usize,
    max_transitions: usize,
) -> Result<(), String> {
    let seed = model.seed();
    let replay = |path: &[Step]| World::replay(plan, seed.as_ref(), path);
    let mut seen = BTreeMap::from([(replay(&[])?.state()?, 0)]);
    report.states = 1;
    let mut queue = VecDeque::from([(0, Vec::new())]);
    while let Some((index, path)) = queue.pop_front() {
        let world = replay(&path)?;
        let state = world.state()?;
        if seen.get(&state) != Some(&index) {
            return Err(format!("replay divergence: {path:?}"));
        }
        let findings = model.inspect(&world, &state.graph, report)?;
        report.checked += 1;
        if !findings.is_empty() {
            let fresh = replay(&path)?;
            let replayed = fresh.state()?;
            if state != replayed
                || model.inspect(&fresh, &replayed.graph, &mut Report::default())? != findings
            {
                return Err(format!("counterexample replay divergence: {path:?}"));
            }
            report.path = path;
            report.findings = findings;
            report.replayed = true;
            return Ok(());
        }
        for step in model.candidates(&state.graph) {
            if report.committed + report.rejected >= max_transitions {
                return Err("transition budget exhausted".into());
            }
            if let Some(count) = report.candidates.get_mut(&step.1.action) {
                *count += 1;
            }
            let branch = replay(&path)?;
            if !branch.execute(&step)? {
                report.rejected += 1;
                if branch.state()? != state {
                    return Err("rejected command changed graph".into());
                }
                continue;
            }
            report.committed += 1;
            model.committed(&step)?;
            let next = branch.state()?;
            let next_index = seen.len();
            if let std::collections::btree_map::Entry::Vacant(entry) = seen.entry(next) {
                if next_index >= max_states {
                    return Err("state budget exhausted".into());
                }
                let mut trace = path.clone();
                trace.push(step);
                queue.push_back((next_index, trace));
                entry.insert(next_index);
                report.states += 1;
            }
        }
    }
    report.complete = true;
    Ok(())
}
