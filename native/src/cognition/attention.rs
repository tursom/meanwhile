use super::{amount, array, integer, Checked, INVALID};
use meanwhile_vm::PlanCache;
use serde::{Deserialize, Serialize};
use serde_json::{json, Map, Value};
use std::cmp::Reverse;

type Fields = Map<String, Value>;
pub(super) const CONFLICT: &str = "conflicting contribution replay";

pub(super) fn share(input: &Value) -> Checked<Value> {
    let capacity = i128::from(amount(&input["capacity"])?);
    let weights = array(&input["weights"])?;
    // A product fits in 126 bits, but the sum of weights need not fit i64.
    let total = weights.iter().try_fold(0i128, |sum, w| -> Checked<i128> {
        Ok(sum + i128::from(amount(w)?))
    })?;
    let mut result = vec![0i64; weights.len()];
    if total != 0 {
        let mut remaining = capacity;
        let mut order = Vec::with_capacity(weights.len());
        for (i, weight) in weights.iter().enumerate() {
            let product = capacity * i128::from(amount(weight)?);
            let whole = product / total;
            result[i] = whole as i64;
            remaining -= whole;
            // Canonical [weight,0,capacity] compares by decimal digits, not magnitude.
            order.push((Reverse(product % total), weight.to_string(), i));
        }
        order.sort_unstable();
        for (_, _, i) in order.into_iter().take(remaining as usize) {
            result[i] += 1;
        }
    }
    Ok(json!(result))
}

// The VM reads a flat namespace. Check the origin of *each* reference before
// binding, including both implicit operands of delta_since.
fn evaluate(
    cache: &mut PlanCache,
    ast: &Value,
    fields: &Fields,
    metrics: &Fields,
) -> Checked<Value> {
    let plan = cache.compile(ast).map_err(|_| INVALID)?;
    let mut bound = Fields::new();
    let mut pending = vec![ast];
    while let Some(node) = pending.pop() {
        if let Some(args) = node["args"].as_array() {
            pending.extend(args);
        } else if node.is_object() {
            for (key, table) in [
                ("field", fields),
                ("anchor", fields),
                ("metric", metrics),
                ("axis", metrics),
            ] {
                if let Some(name) = node[key].as_str() {
                    let value = table.get(name).ok_or(INVALID)?;
                    if !value.is_boolean() && value.as_i64().is_none() {
                        return Err(INVALID);
                    }
                    bound.insert(name.into(), value.clone());
                }
            }
        }
    }
    plan.run(&Value::Object(bound)).map_err(|_| INVALID)
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Level {
    // Alphabetical order for the canonical downgrade tie breaker.
    cost: i64,
    fields: Vec<String>,
    id: String,
}

#[derive(Deserialize, Serialize)]
struct Report {
    score: i64,
    fields: Fields,
    level: String,
    cost: i64,
    // Window-local bookkeeping only. Never part of a rank key.
    #[serde(skip_deserializing, skip_serializing_if = "Option::is_none")]
    group: Option<usize>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Ingress {
    groups: Vec<usize>,
    prior: Vec<Option<Fields>>,
}

fn project(
    top: &Level,
    frame: &Fields,
    slots: &Fields,
    limit: i64,
) -> Checked<(Fields, Fields, String)> {
    let has_text = top
        .fields
        .iter()
        .any(|name| slots.get(name).is_some_and(|s| s["kind"] == "FrameText"));
    let mut features = Fields::new();
    let mut fields = Fields::new();
    let mut largest = Fields::new();
    let mut extra = 0;
    for name in &top.fields {
        let value = frame.get(name).ok_or(INVALID)?;
        let slot = slots.get(name).ok_or(INVALID)?;
        match slot["kind"].as_str() {
            Some("Integer") => {
                let (lo, hi) = (integer(&slot["min"])?, integer(&slot["max"])?);
                if !(lo..=hi).contains(&integer(value)?) {
                    return Err(INVALID);
                }
                if has_text {
                    let longest = if lo.to_string().len() >= hi.to_string().len() {
                        lo
                    } else {
                        hi
                    };
                    largest.insert(name.clone(), longest.into());
                }
            }
            Some("Boolean") if value.is_boolean() => {
                if has_text {
                    largest.insert(name.clone(), false.into());
                }
            }
            Some("FrameText") => {
                let max = amount(&slot["max_utf8_bytes"])?;
                let len = value.as_str().ok_or(INVALID)?.len() as i64;
                if !(1..=4096).contains(&max) || !(1..=max).contains(&len) {
                    return Err(INVALID);
                }
                // Six-byte JSON control escapes; actual words never influence admission.
                extra += 6 * max;
                largest.insert(name.clone(), "".into());
            }
            _ => return Err(INVALID),
        };
        if !value.is_string() {
            features.insert(name.clone(), value.clone());
        }
        fields.insert(name.clone(), value.clone());
    }
    let visible = serde_json::to_string(&features).map_err(|_| INVALID)?;
    let size = if extra == 0 {
        visible.len() as i64
    } else {
        serde_json::to_vec(&largest).map_err(|_| INVALID)?.len() as i64 + extra
    };
    if size > limit {
        return Err(INVALID);
    }
    Ok((fields, features, visible))
}

// Python interns **whole** canonical projection specs (including effective
// route limits), not local IDs. The index is never a ranking criterion.
type RankKey<'a> = (Reverse<i64>, String, i64, &'a str, &'a str, &'a [String]);
struct Offer<'a> {
    key: RankKey<'a>,
    report: Report,
    levels: &'a [Level],
}

fn rank<'a>(
    input: &Value,
    ladders: &'a [Vec<Level>],
    lower: &'a [String],
    ingress: Option<&Ingress>,
) -> Checked<Vec<Offer<'a>>> {
    let plans = array(&input["plans"])?;
    let slots = input["slots"].as_object().ok_or(INVALID)?;
    let values = input["values"].as_object().ok_or(INVALID)?;
    let mut visits = vec![0i64; plans.len()];
    let mut cache = PlanCache::default();
    let mut ranked = Vec::new();
    let candidates = array(&input["candidates"])?;
    let mut seen = Vec::new();
    if let Some(lane) = ingress {
        if lane.groups.len() != candidates.len() || lane.prior.len() > candidates.len() {
            return Err(INVALID);
        }
        seen.resize(lane.prior.len(), None);
    }
    for (index_in_window, item) in candidates.iter().enumerate() {
        let [index, frame, metrics] = array(item)? else {
            return Err(INVALID);
        };
        let i = usize::try_from(amount(index)?).map_err(|_| INVALID)?;
        let plan = plans.get(i).ok_or(INVALID)?;
        visits[i] += 1;
        if visits[i] > amount(&plan["limits"]["max_visited_nodes"])? {
            return Err(INVALID);
        }
        let frame = frame.as_object().ok_or(INVALID)?;
        let metrics = metrics.as_object().ok_or(INVALID)?;
        if frame.iter().any(|(k, v)| {
            metrics.contains_key(k) || !(v.is_string() || v.is_boolean() || v.as_i64().is_some())
        }) || metrics.values().any(|v| v.as_i64().is_none())
        {
            return Err(INVALID);
        }
        let eligible = evaluate(&mut cache, &plan["eligibility_ast"], frame, metrics)?;
        if !eligible.as_bool().ok_or(INVALID)? {
            continue;
        }
        let levels = &ladders[i];
        let top = levels.first().ok_or(INVALID)?;
        let (fields, features, visible) =
            project(top, frame, slots, amount(&plan["limits"]["max_bytes"])?)?;
        // Charge and authorize every physical path first. The verifier requires
        // the same sampling profile for all routes into this projection.
        let group = if let Some(lane) = ingress {
            let id = lane.groups[index_in_window];
            let previous = seen.get_mut(id).ok_or(INVALID)?;
            if let Some(prior) = &lane.prior[id] {
                // A downgraded admission only claimed its visible fields.
                if prior.iter().any(|(k, v)| fields.get(k) != Some(v)) {
                    return Err(CONFLICT);
                }
                continue;
            }
            if let Some(first) = previous {
                if first != &fields {
                    return Err(CONFLICT);
                }
                continue;
            }
            *previous = Some(fields.clone());
            Some(id)
        } else {
            None
        };
        let score = integer(&evaluate(
            &mut cache,
            &input["score_ast"],
            &features,
            values,
        )?)?;
        let names: &[String] = if fields.len() == features.len() {
            &[]
        } else {
            &top.fields
        };
        let key = (
            Reverse(score),
            visible,
            top.cost,
            top.id.as_str(),
            lower[i].as_str(),
            names,
        );
        let report = Report {
            score,
            fields,
            level: top.id.clone(),
            cost: top.cost,
            group,
        };
        ranked.push(Offer {
            key,
            report,
            levels,
        });
    }
    ranked.sort_by(|a, b| a.key.cmp(&b.key));
    // Equal text offers have no authorized order, even among losing offers.
    if ranked
        .windows(2)
        .any(|w| !w[0].key.5.is_empty() && w[0].key == w[1].key)
    {
        return Err(INVALID);
    }
    Ok(ranked)
}

type Ranked<'a> = Vec<(Report, &'a [Level])>;

fn single(policy: &Value, capacity: i64, held: &Value, ranked: Ranked) -> Checked<Value> {
    let mut held = amount(held)?;
    if held > capacity {
        return Err(INVALID);
    }
    let after = held.min(amount(&policy["release_to"])?);
    let request = amount(&policy["request"])?;
    let threshold = amount(&policy["preempt_threshold"])?;
    let mut focus = None;
    let mut free = capacity - held;
    let mut samples = vec![];
    for (i, (mut report, levels)) in ranked.into_iter().enumerate() {
        if i == 0 && report.score >= threshold && request <= capacity - after {
            held = after;
            report.cost = request;
            focus = Some(report);
            free = capacity - held - request;
        } else if let Some(level) = levels.iter().find(|l| l.cost <= free) {
            if level.cost <= 0 {
                return Err(INVALID);
            }
            report
                .fields
                .retain(|k, _| level.fields.binary_search(k).is_ok());
            report.level.clone_from(&level.id);
            report.cost = level.cost;
            free -= level.cost;
            samples.push(report);
        }
    }
    Ok(json!({"held":held,"focus":focus,"samples":samples,"free":free}))
}

#[derive(Deserialize, Serialize, Ord, PartialOrd, Eq, PartialEq)]
#[serde(deny_unknown_fields)]
struct Holding {
    score: i64,
    cost: i64,
    preemptible: bool,
}

fn multi(policy: &Value, capacity: i64, held: &Value, ranked: Ranked) -> Checked<Value> {
    let threshold = amount(&policy["preempt_threshold"])?;
    // Serde also accepts positional arrays for structs. Holdings are records only.
    if !array(held)?.iter().all(Value::is_object) {
        return Err(INVALID);
    }
    let mut slots = Vec::<Holding>::deserialize(held).map_err(|_| INVALID)?;
    let mut free = capacity;
    for slot in &slots {
        if slot.cost <= 0 || slot.cost > free {
            return Err(INVALID);
        }
        free -= slot.cost;
    }
    slots.sort_unstable();
    // Releases consume a prefix. Probe its end without mutating anything
    // until even the strongest proposed victim is strictly weaker.
    let mut weak = vec![];
    let mut total = 0;
    for slot in slots.iter().filter(|s| s.preemptible) {
        total += slot.cost;
        weak.push((total, slot.score));
    }
    let mut used = 0;
    let mut released = 0;
    let mut accepted = vec![];
    for (report, _) in ranked {
        if report.cost <= 0 {
            return Err(INVALID);
        }
        let deficit = report.cost - free;
        if deficit > 0 {
            if report.score < threshold || deficit > total - released {
                continue;
            }
            let end = weak.partition_point(|&(sum, _)| sum < released + deficit);
            let (sum, score) = weak[end];
            if score >= report.score {
                continue;
            }
            free += sum - released;
            released = sum;
            used = end + 1;
        }
        free -= report.cost;
        accepted.push(report);
    }
    slots.retain(|slot| {
        if slot.preemptible && used != 0 {
            used -= 1;
            false
        } else {
            true
        }
    });
    Ok(json!({"held":slots,"accepted":accepted,"free":free}))
}

pub(super) fn run(op: &str, input: &Value) -> Checked<Value> {
    let mut ladders = Vec::new();
    let mut lower = Vec::new();
    let mut ties = Vec::new();
    let ranked: Ranked = if op == "settle" {
        let (reports, levels): (Vec<Report>, Vec<Vec<Level>>) =
            Vec::<(Report, Vec<Level>)>::deserialize(&input["ranked"])
                .map_err(|_| INVALID)?
                .into_iter()
                .unzip();
        ladders = levels;
        reports
            .into_iter()
            .zip(ladders.iter().map(Vec::as_slice))
            .collect()
    } else {
        for plan in array(&input["plans"])? {
            let levels = Vec::<Level>::deserialize(&plan["levels"]).map_err(|_| INVALID)?;
            let rest = levels.get(1..).ok_or(INVALID)?;
            lower.push(serde_json::to_string(rest).map_err(|_| INVALID)?);
            ladders.push(levels);
        }
        let ingress = if op == "receipt_window" {
            Some(Ingress::deserialize(&input["ingress"]).map_err(|_| INVALID)?)
        } else {
            None
        };
        let offers = rank(input, &ladders, &lower, ingress.as_ref())?;
        if ingress.is_some() {
            for pair in offers.windows(2).filter(|w| w[0].key == w[1].key) {
                ties.push((
                    pair[0].report.group.ok_or(INVALID)?,
                    pair[1].report.group.ok_or(INVALID)?,
                ));
            }
        }
        if op == "rank" {
            return Ok(Value::Array(
                offers
                    .into_iter()
                    .map(|o| json!([o.key, o.report, o.levels]))
                    .collect(),
            ));
        }
        offers.into_iter().map(|o| (o.report, o.levels)).collect()
    };
    let capacity = amount(&input["capacity"])?;
    let (policy, held) = (&input["policy"], &input["held"]);
    let result = match input["mode"].as_str() {
        Some("single_focus_preempt") => single(policy, capacity, held, ranked),
        Some("multi_slot_preempt") => multi(policy, capacity, held, ranked),
        _ => Err(INVALID),
    }?;
    // Numeric ties used to be interchangeable. With distinct credentials a
    // split decision would durably select one identity by input order.
    if !ties.is_empty() {
        let mut decisions = vec![None; array(&input["ingress"]["prior"])?.len()];
        for key in ["focus", "accepted", "samples"] {
            let reports = match &result[key] {
                Value::Null => continue,
                Value::Array(items) => items.as_slice(),
                item => std::slice::from_ref(item),
            };
            for report in reports {
                let id = amount(&report["group"])? as usize;
                decisions[id] = Some((key, &report["level"]));
            }
        }
        if ties.iter().any(|&(a, b)| decisions[a] != decisions[b]) {
            return Err(INVALID);
        }
    }
    Ok(result)
}
