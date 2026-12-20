//! Shared by the slice regressions and the mw_verify example. The model owns
//! seed, input domains and independent oracles; checks only see typed bindings.
mod checks;
mod withdrawal;
mod world;

use checks::{inspect, validate, Finding};
pub use checks::{Goal, Rule};
use meanwhile_blueprint::CompiledPackSet;
use meanwhile_model::*;
use meanwhile_runtime::CommandCall;
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, BTreeSet, VecDeque};
use std::sync::Arc;
use world::World;

type Graph = BTreeMap<EntityRef, BTreeMap<CompTypeId, Value>>;
type Step = (ActionPerm, CommandCall);

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Spec {
    pub max_states: usize,
    pub rules: Vec<Rule>,
    pub reachability: Vec<Goal>,
}

#[derive(Default, Serialize, Debug)]
pub struct Report {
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
    pub findings: Vec<Finding>,
    pub path: Vec<Step>,
    pub replayed: bool,
}

pub fn run(spec: &Spec, fault: Option<&str>) -> Result<Report, String> {
    let plan = withdrawal::compile(fault)?;
    let mut report = validate(spec, &plan)?;
    withdrawal::validate_domains(spec)?;
    report.pack_digest = plan
        .pack_digest
        .0
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect();
    let result = explore(&plan, spec, &mut report);
    report.empty_bindings = report
        .bindings
        .iter()
        .filter(|(_, count)| **count == 0)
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
                && report.uncovered.is_empty() =>
        {
            "PASS"
        }
        Ok(()) => {
            report.reason = Some("coverage incomplete".into());
            "INCONCLUSIVE"
        }
    };
    Ok(report)
}

// Exact equality on the entire scoped graph. This model never deletes,
// observes time, consumes deliveries or reuses request IDs.
fn explore(plan: &Arc<CompiledPackSet>, spec: &Spec, report: &mut Report) -> Result<(), String> {
    let mut seen = vec![World::replay(plan, &[])?.graph()?];
    report.states = 1;
    let mut queue = VecDeque::from([(0, Vec::new())]);
    while let Some((index, path)) = queue.pop_front() {
        let world = World::replay(plan, &path)?;
        let graph = world.graph()?;
        if graph != seen[index] {
            return Err(format!("replay divergence: {path:?}"));
        }
        let findings = inspect(&world, &graph, spec, report)?;
        withdrawal::cross_check(&world, &graph, spec, &findings)?;
        report.checked += 1;
        if !findings.is_empty() {
            let fresh = World::replay(plan, &path)?;
            let replayed = fresh.graph()?;
            if graph != replayed
                || inspect(&fresh, &replayed, spec, &mut Report::default())? != findings
            {
                return Err(format!("counterexample replay divergence: {path:?}"));
            }
            report.path = path;
            report.findings = findings;
            report.replayed = true;
            return Ok(());
        }
        for step in withdrawal::candidates(&graph) {
            let branch = World::replay(plan, &path)?;
            if !branch.execute(&step)? {
                report.rejected += 1;
                if branch.graph()? != graph {
                    return Err("rejected command changed graph".into());
                }
                continue;
            }
            report.committed += 1;
            withdrawal::check_receipt(&step)?;
            let next = branch.graph()?;
            if !seen.contains(&next) {
                if seen.len() >= spec.max_states {
                    return Err("state budget exhausted".into());
                }
                let mut trace = path.clone();
                trace.push(step);
                queue.push_back((seen.len(), trace));
                seen.push(next);
                report.states = seen.len();
            }
        }
    }
    report.complete = true;
    Ok(())
}
