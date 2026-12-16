//! Settlement of linked core.System programs. The host resolves registered
//! writable slots; only the turn's private working values are mutated here.
use serde::Deserialize;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::cmp::Reverse;
use std::collections::{BTreeMap, BTreeSet, BinaryHeap, VecDeque};

const MAX_EVENTS: usize = 512;
// The host may reserve part of rulebook's budget, never enlarge it.
const MAX_WORK: usize = 65_536;
const MAX_CHANGES: usize = 4_096;
const LIMIT: i128 = (1 << 53) - 1;

type Fields = BTreeMap<String, String>;

#[derive(Deserialize)]
struct Request {
    fields: BTreeMap<String, Fields>,
    actions: BTreeMap<String, Program>,
    rules: BTreeMap<String, Program>,
    actors: BTreeMap<String, Actor>,
    calls: Vec<Call>,
    seed: String,
    serial: u64,
    start: i64,
    end: i64,
    initial: bool,
    budget: usize,
    remaining: usize,
}

#[derive(Deserialize)]
struct Call {
    actor: String,
    action: String,
}

#[derive(Deserialize)]
struct Program {
    system: String,
    when: Vec<Condition>,
    effects: Vec<Effect>,
    every: Option<i64>,
    event: Option<String>,
}

#[derive(Deserialize)]
#[serde(untagged)]
enum Operand {
    Literal(i64),
    Field(String),
}

#[derive(Deserialize)]
struct Condition {
    field: String,
    op: String,
    value: Operand,
}

#[derive(Deserialize)]
#[serde(untagged)]
enum Effect {
    Emit {
        emit: String,
    },
    Check {
        sides: u64,
        target: Operand,
        success: String,
        failure: String,
    },
    Write {
        field: String,
        op: String,
        value: Operand,
    },
}

#[derive(Deserialize)]
struct Actor {
    systems: BTreeSet<String>,
    slots: BTreeMap<String, Slot>,
}

#[derive(Deserialize)]
struct Slot {
    conflict: bool,
    timed: bool,
    error: Option<String>,
    value: Option<i64>,
    min: Option<i64>,
    max: Option<i64>,
    #[serde(default)]
    kind: String,
    #[serde(default)]
    operations: Vec<String>,
}

impl Slot {
    fn get(&self) -> Result<Option<i64>, String> {
        if let Some(message) = &self.error {
            return Err(message.clone());
        }
        Ok(self.value)
    }

    fn updated(&self, path: &str, op: &str, value: i64) -> Result<i64, String> {
        let permits = |name| self.operations.iter().any(|s| s == name);
        if op == "set" && !permits("set") {
            return Err(format!("{path} 不允许赋值"));
        }
        if self.kind == "Resource" && self.value.is_none() {
            return Err("资源须有 current、capacity".into());
        }
        let mut next = i128::from(value);
        match op {
            "add" => {
                let old = self
                    .value
                    .ok_or_else(|| format!("{} 要求整数", self.kind))?;
                if !permits(if value >= 0 { "increase" } else { "decrease" }) {
                    return Err("类型不支持该增减操作".into());
                }
                // Widen before clamping, then check the rule integer limit.
                next += i128::from(old);
                if let Some(min) = self.min {
                    next = next.max(i128::from(min));
                }
                if let Some(max) = self.max {
                    next = next.min(i128::from(max));
                }
            }
            "set" => {
                if self.min.is_some_and(|min| value < min)
                    || self.max.is_some_and(|max| value > max)
                {
                    return Err(format!("{} 超出范围", self.kind));
                }
            }
            _ => return Err("未知资源操作".into()),
        }
        if next.abs() > LIMIT {
            return Err("规则整数溢出".into());
        }
        Ok(next as i64)
    }
}

struct Change {
    path: String,
    old: Option<i64>,
    new: i64,
}

fn path_for<'a>(fields: &'a Fields, alias: &str) -> Result<&'a str, String> {
    fields
        .get(alias)
        .map(String::as_str)
        .ok_or_else(|| format!("未声明字段：{alias}"))
}

impl Actor {
    fn read(&self, who: &str, fields: &Fields, alias: &str) -> Result<i64, String> {
        let path = path_for(fields, alias)?;
        self.slots
            .get(path)
            .ok_or_else(|| format!("未绑定属性：{path}"))?
            .get()?
            .ok_or_else(|| format!("{who} 属性未初始化：{path}"))
    }

    fn operand(&self, who: &str, fields: &Fields, value: &Operand) -> Result<i64, String> {
        match value {
            Operand::Literal(n) => Ok(*n),
            Operand::Field(alias) => self.read(who, fields, alias),
        }
    }

    fn matches(
        &self,
        who: &str,
        fields: &Fields,
        test: &Condition,
        change: Option<&Change>,
    ) -> Result<bool, String> {
        let threshold = self.operand(who, fields, &test.value)?;
        let op = test.op.as_str();
        if matches!(op, "crosses_below" | "crosses_above") {
            let change = change.ok_or("跨阈值条件只适用于 core.Changed")?;
            if change.path != path_for(fields, &test.field)? {
                return Ok(false);
            }
            let old = || {
                change
                    .old
                    .ok_or_else(|| format!("{who} 属性未初始化：{}", change.path))
            };
            return Ok(if op == "crosses_below" {
                change.new < threshold && threshold <= old()?
            } else {
                old()? <= threshold && threshold < change.new
            });
        }
        let value = self.read(who, fields, &test.field)?;
        Ok(match op {
            "lt" => value < threshold,
            "le" => value <= threshold,
            "eq" => value == threshold,
            "ne" => value != threshold,
            "ge" => value >= threshold,
            "gt" => value > threshold,
            _ => return Err("未知数值比较".into()),
        })
    }
}

type Listeners<'a> = BTreeMap<&'a str, Vec<(&'a str, &'a Program)>>;

struct Turn<'a> {
    fields: &'a BTreeMap<String, Fields>,
    listeners: &'a Listeners<'a>,
    // Each invocation drains before switching actors, including at creation.
    queue: VecDeque<(&'a str, Option<Change>)>,
    seed: &'a str,
    serial: u64,
    now: i64,
    budget: usize,
    remaining: usize,
    effects: Vec<Value>,
    events: Vec<Value>,
}

impl<'a> Turn<'a> {
    fn emit(
        &mut self,
        who: &str,
        event: &'a str,
        check: Option<(u64, u64, i64)>,
    ) -> Result<(), String> {
        if self.events.len() >= MAX_EVENTS {
            return Err("资源事件数量超限".into());
        }
        let mut row = json!({"actor": who, "event": event, "minute": self.now});
        if let Some((roll, sides, target)) = check {
            row["roll"] = roll.into();
            row["sides"] = sides.into();
            row["target"] = target.into();
        }
        self.events.push(row);
        self.queue.push_back((event, None));
        Ok(())
    }

    fn roll(&mut self, who: &str, name: &str, sides: u64) -> Result<u64, String> {
        if !(2..=1_000_000).contains(&sides) {
            return Err("资源骰面数无效".into());
        }
        let raw = format!("{}:{}:{who}:{name}", self.seed, self.serial);
        self.serial = self.serial.checked_add(1).ok_or("规则整数溢出")?;
        // Python's int.from_bytes(digest) is the full big-endian SHA-256 integer.
        let remainder = Sha256::digest(raw)
            .iter()
            .fold(0, |n, &b| (n * 256 + u64::from(b)) % sides);
        Ok(remainder + 1)
    }

    fn execute(
        &mut self,
        who: &str,
        actor: &mut Actor,
        name: &str,
        program: &'a Program,
        change: Option<&Change>,
    ) -> Result<(), String> {
        self.budget = self
            .budget
            .checked_sub(1 + program.when.len() + program.effects.len())
            .ok_or("资源规则计算量超限")?;
        let fields = self.fields.get(&program.system).ok_or("资源系统不存在")?;
        for test in &program.when {
            if !actor.matches(who, fields, test, change)? {
                return if program.event.is_some() || program.every.is_some() {
                    Ok(())
                } else {
                    Err(format!("{who} 不满足动作条件：{name}"))
                };
            }
        }
        for effect in &program.effects {
            match effect {
                Effect::Emit { emit } => self.emit(who, emit, None)?,
                Effect::Check {
                    sides,
                    target,
                    success,
                    failure,
                } => {
                    let roll = self.roll(who, name, *sides)?;
                    let target = actor.operand(who, fields, target)?;
                    let event = if roll as i64 <= target {
                        success
                    } else {
                        failure
                    };
                    self.emit(who, event, Some((roll, *sides, target)))?;
                }
                Effect::Write { field, op, value } => {
                    let path = path_for(fields, field)?;
                    let slot = actor
                        .slots
                        .get(path)
                        .ok_or_else(|| format!("未绑定属性：{path}"))?;
                    if program.every.is_some() && slot.timed {
                        continue;
                    }
                    if slot.conflict {
                        return Err(format!("{who}.{path} 不能重复结算"));
                    }
                    let old = slot.get()?;
                    let input = actor.operand(who, fields, value)?;
                    let new = slot.updated(path, op, input)?;
                    if old == Some(new) {
                        continue;
                    }
                    self.remaining = self.remaining.checked_sub(1).ok_or("资源变更数量超限")?;
                    actor.slots.get_mut(path).ok_or("资源属性不存在")?.value = Some(new);
                    let (owner, field) = match path.strip_prefix("components.") {
                        Some(field) => (format!("character:{who}"), field),
                        None => (who.to_owned(), path),
                    };
                    self.effects
                        .push(json!({"actor": owner, "field": field, "before": old, "after": new}));
                    self.queue.push_back((
                        "core.Changed",
                        Some(Change {
                            path: path.into(),
                            old,
                            new,
                        }),
                    ));
                }
            }
        }
        Ok(())
    }

    fn drain(&mut self, who: &str, actor: &mut Actor) -> Result<(), String> {
        while let Some((event, change)) = self.queue.pop_front() {
            if let Some(listeners) = self.listeners.get(event) {
                for &(key, rule) in listeners {
                    if actor.systems.contains(&rule.system) {
                        self.execute(who, actor, key, rule, change.as_ref())?;
                    }
                }
            }
        }
        Ok(())
    }
}

pub fn run(input: &Value) -> Result<Value, String> {
    let mut request = Request::deserialize(input).map_err(|e| e.to_string())?;
    // Sorted maps reproduce the linker's key order. Heap ties use the rule key.
    let mut listeners = Listeners::new();
    let mut timers = BinaryHeap::new();
    for (key, rule) in &request.rules {
        match (&rule.event, rule.every) {
            (Some(event), None) => listeners.entry(event).or_default().push((key, rule)),
            (None, Some(every @ 1..=10_000_000)) => {
                if !request.initial {
                    let delta = every - request.start.rem_euclid(every);
                    if let Some(due) = request
                        .start
                        .checked_add(delta)
                        .filter(|t| *t <= request.end)
                    {
                        timers.push(Reverse((due, key, every)));
                    }
                }
            }
            _ => return Err("规则须指定 every 或 event 之一".into()),
        }
    }
    let mut turn = Turn {
        fields: &request.fields,
        listeners: &listeners,
        queue: VecDeque::new(),
        seed: &request.seed,
        serial: request.serial,
        now: request.start,
        budget: request.budget.min(MAX_WORK),
        remaining: request.remaining.min(MAX_CHANGES),
        effects: Vec::new(),
        events: Vec::new(),
    };
    if request.initial {
        for (who, actor) in &mut request.actors {
            turn.queue.push_back(("core.Created", None));
            turn.drain(who, actor)?;
        }
    }
    let mut idle = BTreeSet::new();
    while let Some(Reverse((now, key, every))) = timers.pop() {
        turn.now = now;
        let rule = &request.rules[key];
        let checkpoint = (turn.effects.len(), turn.events.len());
        turn.budget = turn
            .budget
            .checked_sub(1 + request.actors.len())
            .ok_or("资源调度超限，请缩短回合")?;
        for (who, actor) in &mut request.actors {
            if actor.systems.contains(&rule.system) {
                turn.execute(who, actor, key, rule, None)?;
                turn.drain(who, actor)?;
            }
        }
        if let Some(next) = now.checked_add(every).filter(|t| *t <= request.end) {
            timers.push(Reverse((next, key, every)));
        }
        // No timer reads the clock. Stop only at a fixed point of all pending rules.
        if checkpoint == (turn.effects.len(), turn.events.len()) {
            idle.insert(key);
            if timers.iter().all(|Reverse((_, k, _))| idle.contains(k)) {
                break;
            }
        } else {
            idle.clear();
        }
    }
    turn.now = request.end;
    for Call {
        actor: who,
        action: key,
    } in &request.calls
    {
        let missing = || format!("{who} 未装配动作：{key}");
        let actor = request.actors.get_mut(who).ok_or_else(missing)?;
        let program = request
            .actions
            .get(key)
            .filter(|p| actor.systems.contains(&p.system))
            .ok_or_else(missing)?;
        turn.execute(who, actor, key, program, None)?;
        turn.drain(who, actor)?;
    }
    let mut output = json!({"serial": turn.serial});
    output["events"] = Value::Array(turn.events);
    output["effects"] = Value::Array(turn.effects);
    Ok(output)
}
