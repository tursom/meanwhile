use super::*;

pub(super) fn wake(at: u64, key: &str) -> String {
    format!("@evaluate/{at:018}/{key}")
}

impl Store<'_> {
    pub(super) fn refresh(&mut self, nodes: &Value, minute: u64) -> Result<()> {
        for (path, node) in nodes.as_object().ok_or("Invalid node edits")? {
            let Some(id) = path.strip_prefix("graph/nodes/") else {
                continue;
            };
            let prefix = format!("@watch/node:{id}/");
            let watches = self.scan(&prefix, &format!("{prefix}~"))?;
            if watches.is_empty() {
                continue;
            }
            let before = self.get(path)?;
            for (_, key) in watches {
                let key = key.as_str().ok_or("Invalid watch index")?;
                let mut c = self.get(&format!("director/{key}"))?;
                let field = text(&c, "watch_field")?;
                let value = &node["properties"][field];
                if value.is_null() {
                    c["resolved"] = json!(true);
                } else if value == &before["properties"][field] {
                    continue;
                } else {
                    let amount = value
                        .as_u64()
                        .filter(|n| *n <= 100)
                        .ok_or("导演观察值必须是 0 至 100 的整数")?;
                    c["salience_components"]["pressure"] = json!(amount as f64 / 100.0);
                    c["total_score"] = Value::Null;
                    c["next_eval_minute"] = json!(minute);
                }
                if self.adapter.is_some() {
                    c = self.call(json!({"op":"candidate","spec":c}))?;
                }
                self.register(c, minute)?;
            }
        }
        Ok(())
    }

    pub(super) fn register(&mut self, mut c: Value, at: u64) -> Result<()> {
        let key = text(&c, "candidate_id")?.to_owned();
        let path = format!("director/{key}");
        let old = self.get(&path)?;
        let mut cooldown = c["cooldown_until"].as_u64().unwrap_or(0);
        if !old.is_null() {
            self.put(wake(number(&old, "next_eval_minute")?, &key), Value::Null);
            self.put(
                format!("@watch/{}/{key}", text(&old, "subgraph_root_id")?),
                Value::Null,
            );
            cooldown = cooldown.max(number(&old, "cooldown_until")?);
        }
        let when = number(&c, "next_eval_minute")?.max(at).max(cooldown);
        if when >= LIMIT {
            return Err("超出模拟时间范围".into());
        }
        c["cooldown_until"] = json!(cooldown);
        c["next_eval_minute"] = json!(when);
        if c["total_score"].is_null() {
            let scores = c["salience_components"].as_object();
            let mut sum = 0.0;
            for v in scores.into_iter().flat_map(|m| m.values()) {
                sum += v.as_f64().ok_or("Invalid score")?;
            }
            c["total_score"] = json!(sum / scores.map_or(1, |m| m.len().max(1)) as f64);
        }
        let root = text(&c, "subgraph_root_id")?;
        let watch = !c["watch_field"].is_null();
        if watch && !root.starts_with("node:") {
            return Err("watch_field 仅支持自定义节点百分比属性".into());
        }
        if c["resolved"] != true {
            self.put(wake(when, &key), json!(key));
            if watch {
                self.put(format!("@watch/{root}/{key}"), json!(key));
            }
        }
        self.put(path, c);
        Ok(())
    }
}

pub(super) struct Director<'a> {
    input: &'a Value,
    config: Value,
    replies: Records,
    pending: Vec<Value>,
    reserved: BTreeMap<u64, u64>,
    outcomes: BTreeMap<&'static str, Vec<String>>,
    used: u64,
}

/// Single-step API shares the window planner's budget and proposal checks.
pub(super) fn step(store: &mut Store, input: &Value) -> Result<Value> {
    let mut director = Director::new(input, input["config"].clone())?;
    director.used = number(input, "used")?;
    director.pending = list(input, "pending")?.to_vec();
    director.reserved =
        serde_json::from_value(input["reserved"].clone()).map_err(|e| e.to_string())?;
    director.beat(
        store,
        text(input, "id")?,
        number(input, "time")?,
        input["window"].clone(),
    )?;
    Ok(
        json!({"used":director.used,"pending":director.pending,"reserved":director.reserved,
        "replies":director.replies,"outcomes":director.outcomes}),
    )
}

impl<'a> Director<'a> {
    pub fn new(input: &'a Value, config: Value) -> Result<Self> {
        let replies = input["simulation"]["director_replies"]
            .as_object()
            .cloned()
            .unwrap_or_default();
        if input["agent_version"].is_null() && !replies.is_empty() {
            return Err("导演答复需要与客户端预演相同的版本".into());
        }
        Ok(Self {
            input,
            config,
            replies,
            pending: vec![],
            reserved: BTreeMap::new(),
            outcomes: BTreeMap::new(),
            used: 0,
        })
    }

    pub fn report(self) -> Result<Value> {
        if !self.replies.is_empty() {
            return Err("导演答复与本回合任务不匹配，请重新预演".into());
        }
        let mut report = json!(self.outcomes);
        report["beats_attempted"] = json!(self.used);
        if !self.pending.is_empty() {
            if self.input["dry_run"] == true {
                report["requests"] = Value::Array(self.pending);
            } else {
                report["deferred"] = Value::Array(
                    self.pending
                        .iter()
                        .map(|v| v["candidate"]["candidate_id"].clone())
                        .collect(),
                );
            }
        }
        Ok(report)
    }

    pub fn beat(&mut self, store: &mut Store, id: &str, tick: u64, window: Value) -> Result<()> {
        if self.used + self.pending.len() as u64
            >= self.config["max_beats_per_commit"].as_u64().unwrap_or(3)
        {
            return Ok(());
        }
        let mut c = store.get(&format!("director/{id}"))?;
        if c.is_null()
            || number(&c, "cooldown_until")? > tick
            || c["requires_player_decision"] == true
            || (window.is_null()
                && (c["resolved"] == true || number(&c, "next_eval_minute")? > tick))
        {
            return Ok(());
        }
        let day = window["peak_at"].as_u64().unwrap_or(tick) / 1440;
        let daily = format!("director_budget/{day}");
        let attempts = store.get(&daily)?.as_u64().unwrap_or(0);
        if attempts.saturating_add(*self.reserved.get(&day).unwrap_or(&0))
            >= self.config["max_beats_per_day"].as_u64().unwrap_or(2)
        {
            return Ok(());
        }
        let context = if let Some(context) = self.input.get("context") {
            context.clone()
        } else if store.adapter.is_some() {
            store.call(json!({"op":"context","target":c["subgraph_root_id"],"time":tick}))?
        } else {
            json!({})
        };
        let mut payload = json!({"candidate":c,"time":tick,"context":context,"window":window,"controlled_id":self.input["controlled_id"]});
        let from_agent = !self.input["agent_version"].is_null() && c["beat"].is_null();
        let proposal = if from_agent {
            let reply = store.call(json!({"op":"identity","payload":payload}))?;
            let task_id = reply.as_str().ok_or("Invalid task ID")?;
            let Some(proposal) = self.replies.remove(task_id) else {
                payload["task_id"] = reply;
                self.pending.push(payload);
                *self.reserved.entry(day).or_default() += 1;
                return Ok(());
            };
            proposal
        } else if self.input["generator"] == true && self.input["dry_run"] != true {
            store.call(json!({"op":"generate","payload":payload}))?
        } else {
            c["beat"].clone()
        };

        // Payment survives a rejected proposal, but none of its facts do.
        self.used += 1;
        store.put(daily, json!(attempts + 1));
        store.begin()?;
        let first = window["first_eligible_at"].as_u64().unwrap_or(tick);
        let accepted = self.propose(store, &proposal, first, tick).is_ok();
        if accepted && number(&c, "next_eval_minute")? <= tick {
            c["resolved"] = json!(true);
            store.register(c.clone(), tick)?;
        }
        store.finish(accepted)?;
        let outcome = if accepted {
            "accepted"
        } else {
            let delay = self.config["failure_cooldown_minutes"]
                .as_u64()
                .unwrap_or(1440);
            c["cooldown_until"] = json!(tick.saturating_add(delay));
            store.register(c, tick)?;
            if from_agent && proposal.is_null() {
                "skipped"
            } else {
                "discarded"
            }
        };
        self.outcomes.entry(outcome).or_default().push(id.into());
        Ok(())
    }

    fn propose(&self, store: &mut Store, proposal: &Value, first: u64, tick: u64) -> Result<()> {
        let events = list(proposal, "events")?;
        if !proposal.as_object().is_some_and(|p| p.len() == 1) || !(1..=8).contains(&events.len()) {
            return Err("导演事件数无效".into());
        }
        let player = self.input["controlled_id"].as_str();
        let controlled =
            |v: &Value| player.is_some_and(|p| v == p || v == &format!("character:{p}"));
        for raw in events {
            let mut event = raw.clone();
            let fields = object(&mut event)?;
            fields.entry("event_type").or_insert(json!("director_beat"));
            fields.entry("valid_time").or_insert(json!(tick));
            if event["event_type"] == "menu_update"
                || list(&event, "actor_ids")?.iter().any(controlled)
                || !(first..=tick).contains(&number(&event, "valid_time")?)
            {
                return Err("导演事件无效".into());
            }
            for spec in list(&event, "projections_spec")? {
                let target = match text(spec, "type")? {
                    "constraint" => spec["target_id"].clone(),
                    "belief" => spec["subject"].clone(),
                    "close_persistent" => store.get(&format!(
                        "constraints/{}",
                        text(spec, "target_constraint_id")?
                    ))?["target_id"]
                        .clone(),
                    _ => return Err("导演投影类型不允许".into()),
                };
                if controlled(&target) {
                    return Err("导演不能决定玩家状态".into());
                }
            }
            store.event(&event, tick, number(self.input, "node")?)?;
        }
        Ok(())
    }
}
