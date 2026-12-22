use super::search::{self, Args, Graph, Model, Report, Step, World};
use meanwhile_blueprint::{
    mw::verify::{Domain, Expectation, Model as Spec},
    ActionStmt, CompiledPackSet,
};
use meanwhile_model::{ActionPerm, EntityId, EntityRef, NodeId, Value};
use meanwhile_runtime::CommandCall;
use serde::Serialize;
use std::{
    borrow::Cow,
    collections::{BTreeMap, BTreeSet},
    sync::Arc,
};

pub(super) struct Verification<'a> {
    pub plan: &'a Arc<CompiledPackSet>,
    pub spec: &'a Spec,
    pub init: Option<&'a str>,
    pub max_bindings: usize,
}

#[derive(Serialize, PartialEq)]
pub(super) struct Finding {
    rule_id: String,
    bindings: Args,
    #[serde(skip_serializing_if = "Option::is_none")]
    evidence: Option<Value>,
}

impl Verification<'_> {
    pub fn run(&self, max_states: usize, max_transitions: usize) -> Report<Finding> {
        let mut report = Report::default();
        for property in &self.spec.properties {
            report.bindings.insert(property.name.clone(), 0);
            if property.expect == Expectation::Cover {
                report.uncovered.insert(property.name.clone());
            }
        }
        for action in &self.spec.actions {
            report.candidates.insert(action.action.clone(), 0);
        }
        if let Err(reason) = self.supported() {
            report.reason = Some(reason);
            return report;
        }
        search::run(self.plan, self, report, max_states, max_transitions)
    }

    // Fail closed before sampling even one random result. Follow emitted
    // events and nested bodies, but don't forbid an unrelated unused action.
    fn supported(&self) -> Result<(), String> {
        use ActionStmt::*;
        let mut pending = Vec::new();
        let mut visited = BTreeSet::new();
        for name in self
            .spec
            .actions
            .iter()
            .map(|a| a.action.as_str())
            .chain(self.init)
        {
            pending.push(&self.plan.actions[name].body);
        }
        while let Some(body) = pending.pop() {
            for stmt in body {
                match stmt {
                    Emit { occurrence, .. } => {
                        if visited.insert(occurrence) {
                            if let Some(reactions) = self.plan.reactions_by_occ.get(occurrence) {
                                pending.extend(reactions.iter().map(|r| &r.body));
                            }
                        }
                    }
                    ForEach { body, .. } | ForEachEdge { body, .. } => pending.push(body),
                    Match { arms, .. } => pending.extend(arms),
                    Guard { .. }
                    | Require { .. }
                    | Let { .. }
                    | Claim { .. }
                    | CreateNode { .. }
                    | CreateEdge { .. }
                    | Patch { .. }
                    | SetField { .. }
                    | Transfer { .. }
                    | ReduceHooks { .. }
                    | Deliver { .. } => (),
                    _ => return Err(format!("unsupported verification statement: {stmt:?}")),
                }
            }
        }
        Ok(())
    }

    // An odometer over each parameter's domain. Never materialize the
    // Cartesian product; a nullary action/predicate gets exactly one tuple.
    fn product<'a>(
        &'a self,
        graph: &Graph,
        bindings: &'a BTreeMap<String, String>,
    ) -> impl Iterator<Item = Args> + 'a {
        let columns: Vec<_> = bindings
            .iter()
            .map(|(key, name)| {
                let values = match &self.spec.domains[name] {
                    Domain::Values(values) => Cow::Borrowed(values.as_slice()),
                    Domain::Fresh(ids) => Cow::Owned(
                        ids.iter()
                            .filter(|id| {
                                !graph.contains_key(&EntityRef::Persistent {
                                    scope: search::scope(),
                                    id: EntityId::Node(NodeId((*id).clone())),
                                })
                            })
                            .cloned()
                            .map(Value::Str)
                            .collect(),
                    ),
                    Domain::Nodes(component) => {
                        let id = self.plan.comp_by_name[component];
                        Cow::Owned(
                            graph
                                .iter()
                                .filter(|(_, comps)| comps.contains_key(&id))
                                .map(|(entity, _)| Value::Ref(entity.clone()))
                                .collect(),
                        )
                    }
                };
                (key, values)
            })
            .collect();
        let mut indices = vec![0; columns.len()];
        let mut done = columns.iter().any(|(_, values)| values.is_empty());
        std::iter::from_fn(move || {
            if done {
                return None;
            }
            let args = columns
                .iter()
                .zip(&indices)
                .map(|((key, values), &i)| ((*key).clone(), values[i].clone()))
                .collect();
            done = true;
            for ((_, values), i) in columns.iter().zip(&mut indices).rev() {
                *i += 1;
                if *i < values.len() {
                    done = false;
                    break;
                }
                *i = 0;
            }
            Some(args)
        })
    }
}

impl Model for Verification<'_> {
    type Finding = Finding;

    fn seed(&self) -> Option<Step> {
        self.init.map(|name| {
            (
                ActionPerm::Write,
                CommandCall {
                    scope: search::scope(),
                    action: name.to_owned(),
                    args: Args::new(),
                },
            )
        })
    }

    fn candidates<'a>(&'a self, graph: &'a Graph) -> Box<dyn Iterator<Item = Step> + 'a> {
        Box::new(self.spec.actions.iter().flat_map(move |entry| {
            let perm = self.plan.actions[&entry.action].required_perm;
            self.product(graph, &entry.args).map(move |args| {
                (
                    perm,
                    CommandCall {
                        scope: search::scope(),
                        action: entry.action.clone(),
                        args,
                    },
                )
            })
        }))
    }

    fn inspect(
        &self,
        world: &World,
        graph: &Graph,
        report: &mut Report<Finding>,
    ) -> Result<Vec<Finding>, String> {
        let mut findings = vec![];
        let mut remaining = self.max_bindings - report.bindings.values().sum::<usize>();
        for property in &self.spec.properties {
            for args in self.product(graph, &property.bindings) {
                remaining = remaining
                    .checked_sub(1)
                    .ok_or("property binding budget exhausted")?;
                *report.bindings.entry(property.name.clone()).or_default() += 1;
                let rows = world.rows(&property.view, args.clone())?;
                if property.expect == Expectation::Empty {
                    for row in rows {
                        findings.push(Finding {
                            rule_id: property.name.clone(),
                            bindings: args.clone(),
                            evidence: Some(row),
                        });
                    }
                    continue;
                }
                let matches = match rows.as_slice() {
                    [] => false,
                    [Value::Map(row)] if row.get("matched") == Some(&Value::Bool(true)) => true,
                    _ => return Err(format!("{}: invalid predicate projection", property.name)),
                };
                if property.expect == Expectation::Cover {
                    if matches {
                        report.uncovered.remove(&property.name);
                        report.reached.insert(property.name.clone());
                    }
                } else if !matches {
                    findings.push(Finding {
                        rule_id: property.name.clone(),
                        bindings: args,
                        evidence: None,
                    });
                }
            }
        }
        Ok(findings)
    }
}
