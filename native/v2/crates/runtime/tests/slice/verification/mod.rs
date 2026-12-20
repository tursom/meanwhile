//! Compatibility adapter for the original YAML model and mutation suite.
mod checks;
#[path = "../../../examples/verification/mod.rs"]
mod search;
mod withdrawal;

use checks::{inspect, validate, Finding};
pub use checks::{Goal, Rule};
use meanwhile_blueprint::CompiledPackSet;
use meanwhile_model::*;
use meanwhile_runtime::CommandCall;
use search::{Graph, Step, World};
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, BTreeSet};
use std::sync::Arc;

pub(crate) type Report = search::Report<Finding>;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Spec {
    pub max_states: usize,
    pub rules: Vec<Rule>,
    pub reachability: Vec<Goal>,
}

pub fn run(spec: &Spec, fault: Option<&str>) -> Result<Report, String> {
    let plan = withdrawal::compile(fault)?;
    let report = validate(spec, &plan)?;
    withdrawal::validate_domains(spec)?;
    Ok(search::run(
        &plan,
        spec,
        report,
        spec.max_states,
        usize::MAX,
    ))
}

fn seed() -> Step {
    (
        ActionPerm::Write,
        CommandCall {
            scope: search::scope(),
            action: "demo.seed.Initialize".into(),
            args: BTreeMap::new(),
        },
    )
}

impl search::Model for Spec {
    type Finding = Finding;

    fn seed(&self) -> Option<Step> {
        Some(seed())
    }

    fn inspect(
        &self,
        world: &World,
        graph: &Graph,
        report: &mut Report,
    ) -> Result<Vec<Finding>, String> {
        let findings = inspect(world, graph, self, report)?;
        withdrawal::cross_check(world, graph, self, &findings)?;
        Ok(findings)
    }

    fn candidates<'a>(&'a self, graph: &'a Graph) -> Box<dyn Iterator<Item = Step> + 'a> {
        Box::new(withdrawal::candidates(graph).into_iter())
    }

    fn committed(&self, step: &Step) -> Result<(), String> {
        withdrawal::check_receipt(step)
    }
}
