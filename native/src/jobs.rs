//! Clock-local settlement of a locked jobs plan. Only job state is returned;
//! the host owns the clock, graph, history and publication of events.
mod activity;
mod competition;
mod draw;

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::{BTreeMap, VecDeque};

const LIMIT: i64 = (1 << 53) - 1;
const ALGORITHM: &str = "jobs.sha256/1";
const RANGE: &str = "integer out of range";
type Result<T> = std::result::Result<T, &'static str>;
type Table<T> = BTreeMap<String, T>;

fn check(condition: bool, err: &'static str) -> Result<()> {
    if condition {
        Ok(())
    } else {
        Err(err)
    }
}

fn int(v: &Value, min: i64) -> Result<i64> {
    v.as_i64()
        .filter(|n| (min..=LIMIT).contains(n))
        .ok_or(RANGE)
}

fn amount(n: i64) -> Result<i64> {
    check((0..=LIMIT).contains(&n), RANGE)?;
    Ok(n)
}

fn add(a: i64, b: i64) -> Result<i64> {
    amount(a.checked_add(b).ok_or(RANGE)?)
}

fn qualified(x: &Value) -> Result<&str> {
    let s = x.as_str().ok_or("invalid identifier")?;
    let (ns, local) = s.split_once('.').ok_or("invalid identifier")?;
    check(
        s.len() <= 81
            && ns.starts_with(|c: char| c.is_ascii_lowercase())
            && ns
                .bytes()
                .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == b'_')
            && local.starts_with(|c: char| c.is_ascii_alphabetic())
            && local
                .bytes()
                .all(|c| c.is_ascii_alphanumeric() || c == b'_'),
        "invalid identifier",
    )?;
    Ok(s)
}

fn name(x: &Value) -> Result<&str> {
    let s = x.as_str().ok_or("invalid identifier")?;
    check(
        s.len() <= 48
            && s.starts_with(|c: char| c.is_ascii_lowercase())
            && s.bytes()
                .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || matches!(c, b'_' | b'-')),
        "invalid identifier",
    )?;
    Ok(s)
}

#[derive(Serialize, Deserialize)]
struct Intent {
    id: String,
    actor: String,
    #[serde(rename = "type")]
    rule: String,
    identity: Value,
    generation: Option<i64>,
    job: Option<String>,
    // Scheduled intents retain their clock and at, even after entering a queue.
    #[serde(flatten)]
    extra: Table<Value>,
}

impl Intent {
    fn key(&self) -> String {
        format!("{}:{}", self.actor, self.id)
    }
    fn binding(&self) -> Value {
        json!(["actor", format!("node:{}", self.actor), self.identity[1]])
    }

    fn event(&self, at: i64, status: &str, data: Value) -> Value {
        let ty = format!("jobs.{}{}", status[..1].to_ascii_uppercase(), &status[1..]);
        let mut e = json!({"type":ty,"source":self.actor,"at":at,"action":self.id,"rule":self.rule,"status":status});
        if let Value::Object(fields) = data {
            e.as_object_mut().unwrap().extend(fields);
        }
        e
    }
    fn emitted(&self, at: i64, status: &str, data: Value, d: &Value) -> Value {
        let mut e = self.event(at, status, data);
        if let Some(ty) = d.get("emit") {
            e["type"] = ty.clone();
        }
        e
    }
}

#[derive(Serialize, Deserialize)]
struct Resource {
    layer: String,
    clock: String,
    generation: i64,
    policy: String,
    #[serde(flatten)]
    state: State,
}

#[derive(Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "lowercase")]
enum State {
    Tool(Tool),
    Stock {
        stock: i64,
        holdings: Table<i64>,
        #[serde(flatten)]
        options: Table<Value>,
    },
}

#[derive(Serialize, Deserialize)]
struct Tool {
    materials: i64,
    holder: Option<String>,
    queue: VecDeque<Waiting>,
    activities: Table<Activity>,
    #[serde(flatten)]
    options: Table<Value>,
}

#[derive(Serialize, Deserialize)]
struct Waiting {
    #[serde(flatten)]
    q: Intent,
    registered: i64,
    expires: i64,
}

#[derive(Serialize, Deserialize)]
struct Activity {
    #[serde(flatten)]
    q: Intent,
    progress: i64,
    paid: i64,
    reserved: i64,
    status: String,
    revision: i64,
    last: i64,
    due: Option<i64>,
}

struct Context<'a> {
    seed: &'a Value,
    facets: &'a Value,
    actions: &'a Value,
    events: Vec<Value>,
}

impl Context<'_> {
    fn identity(&self, actor: &str, layer: &str, clock: Option<&str>) -> Result<Value> {
        let f = &self.facets[actor];
        check(
            f["layer"] == layer && f.get("clock").is_none_or(|c| c == &json!(clock)),
            "actor outside action domain",
        )?;
        let generation = f
            .get("generation")
            .map(|n| int(n, 1))
            .transpose()?
            .unwrap_or(1);
        Ok(json!([f["actor"], generation]))
    }

    fn validate(&self, q: &Intent, r: &Resource) -> Result<()> {
        check(
            q.identity == self.identity(&q.actor, &r.layer, Some(&r.clock))?
                && q.generation == Some(r.generation),
            "stale participant or resource",
        )
    }

    fn roll(&mut self, q: &Intent, now: i64) -> Result<()> {
        let d = &self.actions[&q.rule];
        let layer = d["layer"].as_str().ok_or("unknown layer")?;
        let clock = d["clock"].as_str();
        check(
            q.identity == self.identity(&q.actor, layer, clock)? && q.generation.is_none(),
            "stale participant or resource",
        )?;
        let receipt = draw::draw(
            &json!({"seed":self.seed,"domain":layer,"rule":q.rule,"bindings":[q.binding()],
            "tick":clock.map(|_| now),"trigger":q.key(),"site":"roll","index":0,"low":d["low"],"high":d["high"]}),
        )?;
        self.events
            .push(q.emitted(now, "rolled", json!({"draw":receipt}), d));
        Ok(())
    }

    fn batch(
        &mut self,
        resources: &mut Table<Resource>,
        now: i64,
        mut intents: Vec<Intent>,
        tools: &[String],
        automatic: bool,
    ) -> Result<()> {
        // Cancel precedes pause. Completion and existing waiters precede fresh claims.
        intents.sort_by_cached_key(|q| (self.actions[&q.rule]["op"].as_str(), q.key()));
        let mut groups = Table::<Vec<Intent>>::new();
        for q in intents {
            let d = &self.actions[&q.rule];
            if d["op"] == "roll" {
                self.roll(&q, now)?;
                continue;
            }
            let resource = d["resource"].as_str().ok_or("wrong resource for action")?;
            match d["op"].as_str() {
                Some("start" | "claim") => groups.entry(resource.into()).or_default().push(q),
                Some(op @ ("pause" | "resume" | "cancel")) => {
                    let r = resources
                        .get_mut(resource)
                        .ok_or("wrong resource for action")?;
                    self.validate(&q, r)?;
                    self.control(r, &q, op, now, automatic)?;
                }
                _ => return Err("unknown op"),
            }
        }
        for k in tools {
            self.settle(
                resources.get_mut(k).ok_or("wrong resource for action")?,
                now,
            )?;
        }
        for (k, requests) in groups {
            self.compete(
                &k,
                resources.get_mut(&k).ok_or("wrong resource for action")?,
                now,
                requests,
            )?;
        }
        check(self.events.len() <= 4096, "event budget")
    }
}

fn execute(x: &Value) -> Result<Value> {
    if x["op"] == "draw" {
        return draw::draw(x);
    }
    let now = int(&x["now"], 0)?;
    let mut ctx = Context {
        seed: &x["seed"],
        facets: &x["facets"],
        actions: &x["actions"],
        events: Vec::new(),
    };
    let mut resources =
        Table::<Resource>::deserialize(&x["resources"]).map_err(|_| "invalid resource")?;
    let mut result = match x["op"].as_str() {
        Some("advance") => ctx.advance(&mut resources, x, now)?,
        Some("act") => ctx.act(&mut resources, x, now)?,
        _ => return Err("unknown op"),
    };
    result["resources"] = serde_json::to_value(resources).map_err(|_| "invalid resource")?;
    result["events"] = Value::Array(ctx.events);
    Ok(result)
}

impl Context<'_> {
    fn advance(&mut self, resources: &mut Table<Resource>, x: &Value, until: i64) -> Result<Value> {
        let clock = x["clock"].as_str().ok_or("clock mismatch")?;
        let mut last = int(&x["last"], 0)?;
        check(last <= until, "backward advance")?;
        let tools: Vec<_> = resources
            .iter()
            .filter(|(_, r)| r.clock == clock && matches!(r.state, State::Tool(_)))
            .map(|(k, _)| k.clone())
            .collect();
        let mut due = BTreeMap::<i64, Vec<Intent>>::new();
        let mut pending = Vec::new();
        let schedule = x["schedule"].as_array().ok_or("invalid schedule")?;
        for (index, q) in schedule.iter().enumerate() {
            if q["clock"] == clock && int(&q["at"], 0)? <= until {
                let at = int(&q["at"], 0)?;
                check(at > last, "missed schedule")?;
                due.entry(at)
                    .or_default()
                    .push(Intent::deserialize(q).map_err(|_| "invalid schedule")?);
            } else {
                pending.push(index);
            }
        }
        while last < until {
            let mut now = due.keys().next().copied().unwrap_or(until);
            for k in &tools {
                let t = resources[k].tool()?;
                if let Some(w) = t.queue.front() {
                    now = now.min(w.expires);
                }
                if let Some(a) = t.current().filter(|a| a.status == "running") {
                    now = now.min(a.due.ok_or("stale deadline")?);
                }
            }
            check(last < now, "stale deadline")?;
            for k in &tools {
                self.progress(resources.get_mut(k).unwrap(), last, now)?;
            }
            self.batch(
                resources,
                now,
                due.remove(&now).unwrap_or_default(),
                &tools,
                true,
            )?;
            last = now;
        }
        Ok(json!({"pending":pending,"last":last}))
    }

    fn act(&mut self, resources: &mut Table<Resource>, x: &Value, now: i64) -> Result<Value> {
        let requests = x["requests"]
            .as_array()
            .filter(|v| v.len() <= 32)
            .ok_or("invalid action batch")?;
        let mut seen = Table::new();
        for a in requests {
            check(
                a.as_object().is_some_and(|m| {
                    m.len() == 3 + usize::from(m.contains_key("params"))
                        && ["id", "type", "roles"].iter().all(|k| m.contains_key(*k))
                }),
                "expected id type roles (optional: params)",
            )?;
            let actor = x["active"].as_str().ok_or("invalid identifier")?;
            check(
                a["roles"] == json!({"actor":format!("node:{actor}")}),
                "only the active facet may act",
            )?;
            let rule = qualified(&a["type"])?;
            let d = &self.actions[rule];
            check(
                d.is_object()
                    && d["automatic"] != true
                    && d.get("facet").is_none_or(|f| f == actor),
                "unauthorized action type",
            )?;
            name(&x["active"])?;
            let identity = self.identity(
                actor,
                d["layer"].as_str().ok_or("unknown layer")?,
                d["clock"].as_str(),
            )?;
            let control = matches!(d["op"].as_str(), Some("pause" | "cancel" | "resume"));
            if control {
                check(
                    a["params"]
                        .as_object()
                        .is_some_and(|m| m.len() == 1 && m.contains_key("job")),
                    "expected job (optional: )",
                )?;
            } else {
                check(
                    a.get("params")
                        .is_none_or(|p| p.as_object().is_some_and(|m| m.is_empty())),
                    "expected  (optional: )",
                )?;
            }
            let id = name(&a["id"])?;
            let resource = d["resource"].as_str();
            let generation = resource
                .map(|k| {
                    resources
                        .get(k)
                        .map(|r| r.generation)
                        .ok_or("wrong resource for action")
                })
                .transpose()?;
            let job = if control {
                Some(name(&a["params"]["job"])?.to_owned())
            } else {
                None
            };
            let q = Intent {
                id: id.into(),
                actor: actor.into(),
                rule: rule.into(),
                identity,
                generation,
                job,
                extra: Table::new(),
            };
            check(x["clock"] == d["clock"], "wrong action clock")?;
            let key = q.key();
            let record = json!(q);
            if let Some(old) = seen.get(&key).or_else(|| x["seen"].get(&key)) {
                check(old == &record, "conflicting intent id")?;
                continue;
            }
            seen.insert(key, record);
            let tools = if control {
                vec![resource.ok_or("wrong resource for action")?.into()]
            } else {
                vec![]
            };
            self.batch(resources, now, vec![q], &tools, false)?;
        }
        Ok(json!({"seen":seen}))
    }
}

pub fn run(input: &Value) -> std::result::Result<Value, String> {
    execute(input).map_err(|e| format!("jobs: {e}"))
}
