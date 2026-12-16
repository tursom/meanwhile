use super::{
    director::{wake, Director},
    *,
};
use std::collections::VecDeque;

#[derive(Default)]
struct Window {
    start: u64,
    end: u64,
    node: u64,
    reason: Option<String>,
    executed: Vec<String>,
    menu: BTreeMap<String, Records>,
    // FIFO within a minute and priority, including dynamically added work.
    queue: BTreeMap<(u64, bool), VecDeque<String>>,
    pool: BTreeMap<String, Value>,
}

impl Window {
    fn push(&mut self, at: u64, evaluation: bool, key: String) {
        if at <= self.end {
            self.queue
                .entry((self.start.max(at), evaluation))
                .or_default()
                .push_back(key);
        }
    }

    fn event(&mut self, store: &mut Store, raw: &Value, tick: u64) -> Result<()> {
        let Some(event) = store.event(raw, tick, self.node)? else {
            return Ok(());
        };
        if event["event_type"] == "menu_update" {
            if event["valid_time"] != tick {
                return Err("历史商品记录不能覆盖当前菜单".into());
            }
            let room = text(&event, "location_id")?
                .strip_prefix("scene:")
                .ok_or("Invalid menu scene")?;
            let menu = event["facts"]["menu"].as_object().ok_or("Invalid menu")?;
            self.menu
                .entry(room.into())
                .or_default()
                .extend(menu.clone());
        }
        for spec in list(&event, "projections_spec")? {
            if spec["type"] != "director_candidate" {
                continue;
            }
            let id = text(spec, "candidate_id")?;
            let candidate = store.get(&format!("director/{id}"))?;
            if candidate["resolved"] == true {
                if let Some(window) = self.pool.get_mut(id) {
                    window["final_score"] = json!(0);
                    window["resolved_at"] = json!(tick);
                }
            } else {
                self.push(
                    tick.max(number(&candidate, "next_eval_minute")?),
                    true,
                    id.into(),
                );
            }
        }
        Ok(())
    }

    fn task(&mut self, store: &mut Store, path: String, tick: u64) -> Result<()> {
        let task = store.get(&path)?;
        let id = text(&task, "task_id")?;
        let due = number(&task, "due_time")?;
        if due > tick || path != format!("scheduled/{id}") {
            return Err("Invalid schedule index".into());
        }
        store.put(path, Value::Null);
        store.put(format!("@schedule/{due:018}/{id}"), Value::Null);
        self.executed.push(id.into());
        self.event(store, &task["event"], tick)?;
        for child in list(&task, "followups")? {
            let path = store.schedule(child, tick)?;
            self.push(number(child, "due_time")?, false, path);
        }
        if task["requires_player_decision"] == true {
            self.reason.get_or_insert_with(|| reason(&task));
        }
        Ok(())
    }

    fn drain(&mut self, store: &mut Store, director: &mut Director, threshold: u64) -> Result<()> {
        let aggregate = self.end - self.start > threshold;
        for (prefix, evaluation) in [("@schedule/", false), ("@evaluate/", true)] {
            for (path, key) in store.scan(prefix, &format!("{prefix}{:018}/~", self.end))? {
                let minute = path
                    .split('/')
                    .nth(1)
                    .and_then(|s| s.parse().ok())
                    .ok_or("Invalid queue index")?;
                self.push(
                    minute,
                    evaluation,
                    key.as_str().ok_or("Invalid queue key")?.into(),
                );
            }
        }
        while let Some((&(tick, _), _)) = self.queue.first_key_value() {
            for key in self.queue.remove(&(tick, false)).into_iter().flatten() {
                self.task(store, key, tick)?;
            }
            let mut ready = BTreeMap::new();
            for id in self.queue.remove(&(tick, true)).into_iter().flatten() {
                let path = format!("director/{id}");
                let mut c = store.get(&path)?;
                if c.is_null() || c["resolved"] == true {
                    continue;
                }
                let at = number(&c, "next_eval_minute")?;
                let wakeup = wake(at, &id);
                if at > tick || store.get(&wakeup)?.is_null() {
                    continue;
                }
                if c["requires_player_decision"] == true {
                    self.reason.get_or_insert_with(|| reason(&c));
                    store.put(wakeup, Value::Null);
                    store.put(
                        format!("@watch/{}/{id}", text(&c, "subgraph_root_id")?),
                        Value::Null,
                    );
                    c["resolved"] = json!(true);
                    store.put(path, c);
                } else {
                    ready.insert(id, c["total_score"].as_f64().ok_or("Invalid score")?);
                }
            }
            if self.reason.is_some() {
                self.end = tick;
                break;
            }
            let mut ready: Vec<_> = ready.into_iter().collect();
            // Stable sort preserves the ID tie-break from the ordered map.
            ready.sort_by(|a, b| b.1.total_cmp(&a.1));
            for (id, score) in ready {
                if aggregate {
                    observe(
                        self.pool.entry(id.clone()).or_default(),
                        &id,
                        tick,
                        score,
                        false,
                    );
                } else {
                    director.beat(store, &id, tick, Value::Null)?;
                }
            }
        }
        let mut pool: Vec<_> = std::mem::take(&mut self.pool).into_iter().collect();
        let score = |v: &Value, key: &str| v[key].as_f64().unwrap_or_default();
        pool.sort_by(|(_, a), (_, b)| {
            score(b, "peak_score")
                .total_cmp(&score(a, "peak_score"))
                .then_with(|| score(b, "final_score").total_cmp(&score(a, "final_score")))
        });
        for (id, window) in pool {
            director.beat(store, &id, self.end, window)?;
        }
        Ok(())
    }

    fn endpoint(&mut self, store: &mut Store, edits: &Value, evolution: bool) -> Result<()> {
        let events = list(edits, "events")?;
        let fields = list(edits, "fields")?;
        if evolution {
            for event in events {
                if let Some(at) = event.get("valid_time") {
                    if !at.is_u64()
                        || (at.as_u64().unwrap_or_default() < self.end
                            && (event["event_type"] != "note"
                                || !list(event, "projections_spec")?.is_empty()
                                || !list(event, "causal_parents")?.is_empty()))
                    {
                        return Err("无法证明历史补录不影响已结算事实，请从影响发生前分叉".into());
                    }
                }
            }
            if fields.iter().any(|f| {
                f.get("valid_from")
                    .is_some_and(|t| !matches!(t.as_u64(),Some(n) if n>=self.end))
            }) {
                return Err("不能追溯修改已结算区间的宏观场，请从更早节点分叉".into());
            }
        }
        if !fields.is_empty()
            || ["field_types", "profiles"]
                .iter()
                .any(|&k| edits[k].as_object().is_some_and(|m| !m.is_empty()))
        {
            let mut intervals = fields.to_vec();
            for f in &mut intervals {
                let f = object(f)?;
                f.entry("valid_from").or_insert(json!(self.end));
                f.entry("valid_to").or_insert(Value::Null);
            }
            store.project(json!({"op":"macro","field_types":edits["field_types"],"fields":intervals,"profiles":edits["profiles"],"time":self.end}))?;
        }
        if !edits["director_config"].is_null() {
            store.put("simulation/config".into(), edits["director_config"].clone());
        }
        for event in events {
            self.event(store, event, self.end)?;
        }
        store.schedule_batch(list(edits, "schedule")?, self.end, self.node)
    }

    fn menus(&self, store: &mut Store, draft: &mut Value) -> Result<()> {
        for (room, menu) in &self.menu {
            let mut scene = &mut *draft;
            for key in ["changes", "scenes", room] {
                scene = object(scene)?.entry(key).or_insert_with(|| json!({}));
            }
            let current = object(scene)?.entry("menu").or_insert_with(|| json!({}));
            let current = current.as_object_mut().ok_or("手动菜单与已生效上新冲突")?;
            for (name, value) in menu {
                if current.get(name).is_some_and(|v| v != value) {
                    return Err("手动菜单与已生效上新冲突".into());
                }
                current.insert(name.clone(), value.clone());
            }
        }
        for (room, scene) in draft["changes"]["scenes"].as_object().into_iter().flatten() {
            if let Some(menu) = scene.get("menu") {
                store.call(json!({"op":"admit","target":format!("scene:{room}"),"menu":menu,"time":self.end}))?;
            }
        }
        Ok(())
    }
}

pub(super) fn observe(window: &mut Value, id: &str, tick: u64, score: f64, decision: bool) {
    if window.is_null() {
        *window = json!({
            "candidate_id":id,"first_eligible_at":tick,"peak_at":tick,"peak_score":score,
            "activation_count":0,"requires_player_decision":decision
        });
    }
    if score > window["peak_score"].as_f64().unwrap_or_default() {
        window["peak_at"] = json!(tick);
        window["peak_score"] = json!(score);
    }
    window["activation_count"] = json!(window["activation_count"]
        .as_u64()
        .unwrap_or_default()
        .saturating_add(1));
    window["final_score"] = json!(score);
    window["resolved_at"] = Value::Null;
}

fn reason(v: &Value) -> String {
    v["reason"].as_str().unwrap_or("需要玩家决定").into()
}

pub(super) fn plan(store: &mut Store, input: &Value) -> Result<Value> {
    let start = number(input, "start")?;
    let mut draft = input["turn"].clone();
    let status = if input["dry_run"] == true {
        "dry_run_ok"
    } else {
        "committed"
    };
    if draft.get("advance").is_some() {
        return Ok(
            json!({"draft":draft,"report":{"status":status,"actual_end_time":start,"target_time":start,"reason":null,"executed":[],"director":{}}}),
        );
    }
    let target = start
        .checked_add(number(&draft, "minutes")?)
        .filter(|&t| t < LIMIT)
        .ok_or("超出模拟时间范围")?;
    let mut director = Director::new(input, store.get("simulation/config")?)?;
    let forecast = if store.adapter.is_some() {
        store.call(json!({"op":"forecast","target":target}))?
    } else {
        input["forecast"].clone()
    };
    let stop = if forecast["interrupted"] == true {
        number(&forecast, "actual_until")?
    } else {
        target
    };
    if !(start..=target).contains(&stop) {
        return Err("Invalid simulation endpoint".into());
    }
    let mut window = Window {
        start,
        end: stop,
        node: number(input, "node")?,
        ..Default::default()
    };
    window.drain(
        store,
        &mut director,
        input["threshold"].as_u64().unwrap_or(10080),
    )?;
    if window.end == stop && forecast["interrupted"] == true {
        window.reason = Some(reason(&forecast));
    }
    let budget = director.report()?;
    let status = if let Some(reason) = &window.reason {
        let mut interrupted =
            json!({"input":draft["input"],"narration":reason,"minutes":window.end-start});
        if !draft["start_clock"].is_null() {
            interrupted["start_clock"] = draft["start_clock"].clone();
        }
        draft = interrupted;
        "interrupted"
    } else {
        object(&mut draft)?.remove("simulation");
        window.endpoint(store, &input["simulation"], input["evolution"] == true)?;
        status
    };
    window.menus(store, &mut draft)?;
    Ok(
        json!({"draft":draft,"report":{"status":status,"actual_end_time":window.end,"target_time":target,
        "reason":window.reason,"executed":window.executed,"director":budget}}),
    )
}
