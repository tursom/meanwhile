use super::*;

impl Resource {
    pub(super) fn tool(&self) -> Result<&Tool> {
        match &self.state {
            State::Tool(t) => Ok(t),
            _ => Err("wrong resource for action"),
        }
    }

    pub(super) fn tool_mut(&mut self) -> Result<&mut Tool> {
        match &mut self.state {
            State::Tool(t) => Ok(t),
            _ => Err("wrong resource for action"),
        }
    }
}

pub(super) fn reserve(d: &Value) -> Result<i64> {
    amount(
        int(&d["cost"], 0)?
            .checked_mul(int(&d["duration"], 1)?)
            .ok_or(RANGE)?,
    )
}

impl Tool {
    pub(super) fn current(&self) -> Option<&Activity> {
        self.activities.get(self.holder.as_ref()?)
    }

    pub(super) fn start(&mut self, q: Intent, d: &Value, now: i64) -> Result<Value> {
        let reserved = reserve(d)?;
        if reserved > self.materials {
            return Ok(q.event(now, "denied", json!({"reason":"materials"})));
        }
        let key = q.key();
        check(
            self.holder.is_none() && !self.activities.contains_key(&key),
            "duplicate occupation",
        )?;
        let due = Some(add(now, int(&d["duration"], 1)?)?);
        let event = q.event(now, "granted", json!({"resource":d["resource"]}));
        self.holder = Some(key.clone());
        self.materials -= reserved;
        self.activities.insert(
            key,
            Activity {
                q,
                progress: 0,
                paid: 0,
                reserved,
                status: "running".into(),
                revision: 1,
                last: now,
                due,
            },
        );
        Ok(event)
    }
}

impl Context<'_> {
    pub(super) fn control(
        &mut self,
        r: &mut Resource,
        q: &Intent,
        op: &str,
        now: i64,
        automatic: bool,
    ) -> Result<()> {
        let job = q.job.as_deref().ok_or("invalid identifier")?;
        let key = format!("{}:{job}", q.actor);
        let t = r.tool()?;
        let Some(a) = t.activities.get(&key) else {
            if op == "cancel" {
                if let Some(i) = t.queue.iter().position(|w| w.q.key() == key) {
                    self.validate(&t.queue[i].q, r)?;
                    r.tool_mut()?.queue.remove(i);
                    self.events
                        .push(q.event(now, "cancelled", json!({"job":job,"refunded":0})));
                    return Ok(());
                }
            }
            return check(automatic, "unknown or foreign activity");
        };
        self.validate(&a.q, r)?;
        let d = &self.actions[&a.q.rule];
        let t = r.tool_mut()?;
        let a = t
            .activities
            .get_mut(&key)
            .ok_or("unknown or foreign activity")?;
        let owns = t.holder.as_ref() == Some(&key);
        let status = match op {
            "resume" => {
                check(a.status == "paused", "not paused")?;
                if t.holder.is_some() && !owns {
                    self.events.push(q.event(
                        now,
                        "denied",
                        json!({"job":job,"reason":"occupied"}),
                    ));
                    return Ok(());
                }
                t.holder = Some(key.clone());
                a.status = "running".into();
                a.last = now;
                a.due = Some(add(now, int(&d["duration"], 1)? - amount(a.progress)?)?);
                "resumed"
            }
            "pause" => {
                if automatic && a.status == "paused" {
                    return Ok(());
                }
                check(a.status == "running" && owns, "not running")?;
                a.status = "paused".into();
                a.due = None;
                if d["release_on_pause"] == true {
                    t.holder = None;
                }
                "paused"
            }
            _ => {
                if owns {
                    t.holder = None;
                }
                "cancelled"
            }
        };
        a.revision = add(a.revision, 1)?;
        let refund = if op == "cancel" && d["refund_unused"] == true {
            a.reserved
        } else {
            0
        };
        t.materials = add(t.materials, refund)?;
        self.events.push(q.event(
            now,
            status,
            json!({"job":job,"progress":a.progress,"paid":a.paid,"refunded":refund}),
        ));
        if op == "cancel" {
            t.activities.remove(&key);
        }
        Ok(())
    }

    pub(super) fn settle(&mut self, r: &mut Resource, now: i64) -> Result<()> {
        if let Some(a) = r.tool()?.current().filter(|a| a.due == Some(now)) {
            self.validate(&a.q, r)?;
            let d = &self.actions[&a.q.rule];
            let key = a.q.key();
            check(
                r.tool()?.holder.as_ref() == Some(&key)
                    && d["duration"] == a.progress
                    && a.reserved == 0,
                "invalid completion",
            )?;
            self.events.push(a.q.emitted(
                now,
                "completed",
                json!({"paid":a.paid,"resource":d["resource"]}),
                d,
            ));
            let t = r.tool_mut()?;
            t.holder = None;
            t.activities.remove(&key);
        }
        while let Some(w) = r.tool()?.queue.front() {
            let expired = w.expires <= now;
            if !expired && r.tool()?.holder.is_some() {
                break;
            }
            self.validate(&w.q, r)?;
            let t = r.tool_mut()?;
            let Waiting {
                mut q,
                registered,
                expires,
            } = t.queue.pop_front().unwrap();
            let d = &self.actions[&q.rule];
            self.events.push(if expired {
                q.event(now, "denied", json!({"reason":"timeout"}))
            } else {
                // Promotion copies the complete waiting record into the activity.
                q.extra.insert("registered".into(), json!(registered));
                q.extra.insert("expires".into(), json!(expires));
                t.start(q, d, now)?
            });
        }
        Ok(())
    }

    pub(super) fn progress(&self, r: &mut Resource, last: i64, now: i64) -> Result<()> {
        let Some(a) = r.tool()?.current().filter(|a| a.status == "running") else {
            return Ok(());
        };
        self.validate(&a.q, r)?;
        check(a.last == last, "inconsistent progress baseline")?;
        let elapsed = now - last;
        let rate = int(&self.actions[&a.q.rule]["cost"], 0)?;
        let cost = elapsed.checked_mul(rate).ok_or(RANGE)?;
        let t = r.tool_mut()?;
        let a = t.activities.get_mut(t.holder.as_ref().unwrap()).unwrap();
        a.last = now;
        a.progress = add(a.progress, elapsed)?;
        a.paid = add(a.paid, cost)?;
        a.reserved = add(a.reserved, -cost)?;
        Ok(())
    }
}
