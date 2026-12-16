use super::*;

impl Store<'_> {
    pub(super) fn merge(&mut self, event: &Value) -> Result<bool> {
        let id = text(event, "event_id")?;
        let path = format!("causal/events/{id}");
        let old = self.get(&path)?;
        if !old.is_null() {
            // Compare JSON bodies, not numeric coercions (true, 1, 1.0 differ).
            let mut body = event.clone();
            body["recorded_at"] = old["recorded_at"].clone();
            if body != old {
                return Err(format!("Conflicting event_id: {id}"));
            }
            return Ok(false);
        }
        let at = number(event, "valid_time")?;
        let node = number(event, "recorded_at")?;
        for parent in list(event, "causal_parents")? {
            let parent = parent.as_str().ok_or("Invalid causal_parents")?;
            let prior = self.get(&format!("causal/events/{parent}"))?;
            if prior.is_null() {
                return Err(format!("Missing parent: {parent}"));
            }
            if number(&prior, "valid_time")? > at || number(&prior, "recorded_at")? > node {
                return Err(format!("Parent in the future: {parent}"));
            }
        }
        self.put(path, event.clone());
        Ok(true)
    }

    /// Return only newly admitted events: replay must not rearm a wakeup or
    /// change today's menu. The host validates model-specific fields.
    pub(super) fn event(&mut self, raw: &Value, tick: u64, node: u64) -> Result<Option<Value>> {
        let mut event = raw.clone();
        let fields = object(&mut event)?;
        fields.entry("valid_time").or_insert(json!(tick));
        fields.insert("recorded_at".into(), json!(node));
        if !matches!(event["valid_time"].as_u64(), Some(n) if n <= tick) {
            return Err("未来事实请登记为定时事件".into());
        }
        if self.adapter.is_some() {
            event = self.call(json!({"op":"event", "event": event}))?;
        } else {
            let fields = object(&mut event)?;
            for name in [
                "actor_ids",
                "target_ids",
                "causal_parents",
                "projections_spec",
            ] {
                fields.entry(name).or_insert(json!([]));
            }
            fields.entry("facts").or_insert(json!({}));
            fields.entry("location_id").or_insert(Value::Null);
        }
        if text(&event, "event_id")?.starts_with("outcome:") {
            return Err("outcome: 事件只能由变换结果生成".into());
        }
        let menu = text(&event, "event_type")? == "menu_update";
        if !self.merge(&event)? {
            return Ok(None);
        }
        let mut project = menu;
        for spec in list(&event, "projections_spec")? {
            if spec["type"] == "director_candidate" {
                let candidate = if self.adapter.is_some() {
                    self.call(json!({"op":"candidate","spec":spec}))?
                } else {
                    spec.clone()
                };
                self.register(candidate, number(&event, "valid_time")?)?;
            } else {
                project = true;
            }
        }
        if project {
            self.project(json!({"op":"project","event":event}))?;
        }
        Ok(Some(event))
    }

    pub(super) fn schedule(&mut self, task: &Value, now: u64) -> Result<String> {
        let due = number(task, "due_time")?;
        if due <= now || due >= LIMIT {
            return Err("定时事件必须晚于登记时刻".into());
        }
        let id = text(task, "task_id")?;
        let path = format!("scheduled/{id}");
        if !self.get(&path)?.is_null() {
            return Err("定时事件 ID 重复".into());
        }
        self.put(path.clone(), task.clone());
        self.put(format!("@schedule/{due:018}/{id}"), json!(path));
        Ok(path)
    }

    pub(super) fn schedule_batch(&mut self, tasks: &[Value], now: u64, node: u64) -> Result<()> {
        if tasks.is_empty() {
            return Ok(());
        }
        // Validate all descendants on one disposable branch, so a future child
        // can refer to a future parent without exposing either fact now.
        let mut pending: Vec<_> = tasks.iter().map(|t| (now, t)).collect();
        let mut ordered = BTreeMap::new();
        let mut seen = BTreeSet::new();
        while let Some((parent, t)) = pending.pop() {
            let due = number(t, "due_time")?;
            let id = text(t, "task_id")?;
            if due <= parent || due >= LIMIT {
                return Err("定时事件必须晚于登记时刻".into());
            }
            if !seen.insert(id) || !self.get(&format!("scheduled/{id}"))?.is_null() {
                return Err("定时事件 ID 重复".into());
            }
            ordered.insert((due, id), &t["event"]);
            pending.extend(list(t, "followups")?.iter().map(|child| (due, child)));
        }
        self.begin()?;
        for ((due, _), event) in ordered {
            if event
                .get("valid_time")
                .is_some_and(|v| v.as_u64() != Some(due))
            {
                return Err("计划事件的生效时间必须等于到期时间".into());
            }
            self.event(event, due, node)?;
        }
        self.finish(false)?;
        for task in tasks {
            self.schedule(task, now)?;
        }
        Ok(())
    }
}
