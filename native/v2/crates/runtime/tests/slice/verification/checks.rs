use super::*;
use meanwhile_blueprint::{QueryStmt, TargetKind};
use meanwhile_runtime::validate_value_in;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rule {
    pub id: String,
    pub view: String,
    pub bind: BTreeMap<String, String>,
    pub expect: String,
    pub severity: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Goal {
    pub component: String,
    pub field: String,
    pub values: Vec<String>,
}

impl Goal {
    fn key(&self, value: &str) -> String {
        format!("{}.{}={value}", self.component, self.field)
    }
}

#[derive(Debug, PartialEq, Serialize)]
pub struct Finding {
    pub rule_id: String,
    pub view: String,
    pub severity: String,
    pub subject: EntityRef,
    pub reason: String,
    #[serde(flatten)]
    pub details: BTreeMap<String, Value>,
}

fn node_component(plan: &CompiledPackSet, name: &str) -> Result<CompTypeId, String> {
    let id = *plan
        .comp_by_name
        .get(name)
        .ok_or_else(|| format!("unknown component: {name}"))?;
    let schema = &plan.comp_schemas[&id];
    if schema.target != TargetKind::Node || schema.ephemeral {
        return Err(format!("expected persistent node component: {name}"));
    }
    Ok(id)
}

pub(super) fn validate(spec: &Spec, plan: &CompiledPackSet) -> Result<Report, String> {
    if spec.max_states == 0 || spec.rules.is_empty() || spec.reachability.is_empty() {
        return Err("positive max_states, rules and reachability required".into());
    }
    let mut report = Report::default();
    let mut views = BTreeSet::new();
    for rule in &spec.rules {
        if rule.id.is_empty() || report.bindings.insert(rule.id.clone(), 0).is_some() {
            return Err(format!("empty or duplicate rule id: {}", rule.id));
        }
        if !views.insert(&rule.view)
            || rule.expect != "empty"
            || !matches!(rule.severity.as_str(), "error" | "warning")
        {
            return Err(format!(
                "{}: duplicate view or unsupported expectation/severity",
                rule.id
            ));
        }
        let view = plan
            .views
            .get(&rule.view)
            .ok_or_else(|| format!("unknown view: {}", rule.view))?;
        if rule.bind.len() != 1
            || view.params.len() != 1
            || view.params.keys().ne(rule.bind.keys())
            || !view.params.values().all(|ty| ty == "ref(node)")
        {
            return Err(format!(
                "{}: bind exactly one node parameter {:?}",
                rule.id, view.params
            ));
        }
        node_component(plan, rule.bind.values().next().unwrap())?;
        // Only direct projections: a successful bounded index page is not a proof.
        let [QueryStmt::Project { fields, .. }] = view.body.as_slice() else {
            return Err(format!("{}: expected a single projection", rule.id));
        };
        if !fields.contains_key("subject")
            || !fields.contains_key("reason")
            || ["rule_id", "severity", "view", "path"]
                .iter()
                .any(|k| fields.contains_key(*k))
        {
            return Err(format!("{}: invalid diagnostic columns", rule.id));
        }
    }
    for goal in &spec.reachability {
        let id = node_component(plan, &goal.component)?;
        let field = plan.comp_schemas[&id]
            .fields
            .get(&goal.field)
            .ok_or_else(|| format!("unknown field: {}.{}", goal.component, goal.field))?;
        if goal.values.is_empty() {
            return Err("empty reachability values".into());
        }
        for value in &goal.values {
            validate_value_in(&Value::Str(value.clone()), &field.ty, &plan.enums, &|_| {
                Ok(false)
            })
            .map_err(|_| format!("invalid reachability target: {}", goal.key(value)))?;
            if !report.uncovered.insert(goal.key(value)) {
                return Err(format!("duplicate target: {}", goal.key(value)));
            }
        }
    }
    Ok(report)
}

pub(super) fn inspect(
    world: &World,
    graph: &Graph,
    spec: &Spec,
    report: &mut Report,
) -> Result<Vec<Finding>, String> {
    let mut findings = vec![];
    for (id, components) in graph {
        for goal in &spec.reachability {
            if let Some(Value::Map(fields)) =
                components.get(&world.plan.comp_by_name[&goal.component])
            {
                if let Some(Value::Str(value)) = fields.get(&goal.field) {
                    let target = goal.key(value);
                    if report.uncovered.remove(&target) {
                        report.reached.insert(target);
                    }
                }
            }
        }
        for rule in &spec.rules {
            let (param, domain) = rule.bind.first_key_value().unwrap();
            if !components.contains_key(&world.plan.comp_by_name[domain]) {
                continue;
            }
            *report.bindings.entry(rule.id.clone()).or_default() += 1;
            for row in world.rows(&rule.view, [(param.clone(), Value::Ref(id.clone()))].into())? {
                let Value::Map(mut details) = row else {
                    return Err(format!("{}: expected a diagnostic map", rule.id));
                };
                let (Some(Value::Ref(subject)), Some(Value::Str(reason))) =
                    (details.remove("subject"), details.remove("reason"))
                else {
                    return Err(format!("{}: expected subject: node, reason: str", rule.id));
                };
                if subject != *id || reason.trim().is_empty() {
                    return Err(format!("{}: wrong subject or blank reason", rule.id));
                }
                findings.push(Finding {
                    rule_id: rule.id.clone(),
                    view: rule.view.clone(),
                    severity: rule.severity.clone(),
                    subject,
                    reason,
                    details,
                });
            }
        }
    }
    Ok(findings)
}
