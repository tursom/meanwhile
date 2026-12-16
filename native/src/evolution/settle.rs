use super::*;
use writes::{Flow, Ident, Proposal};

#[derive(Default, Clone, Serialize)]
struct Cause(Vec<String>, String);

type Binding<'a> = (&'a Rule, &'a str);
type Job<'a> = (&'a Rule, &'a str, Cause);

struct Settlement<'a> {
    graph: Graph<'a>,
    clock: &'a str,
    now: i64,
    ticks: Vec<Binding<'a>>,
    watchers: Vec<Binding<'a>>,
    handlers: BTreeMap<&'a str, Vec<Binding<'a>>>,
    remainders: Object,
    watched: Object,
    pending: BTreeMap<i64, Vec<Value>>,
    dirty: BTreeSet<(&'a str, &'a str)>,
    events: Vec<Value>,
    queued: usize,
    writes_left: usize,
    event_limit: usize,
    fanout: usize,
    deltas: usize,
}

pub(super) fn run<'a>(graph: Graph<'a>, rules: &'a [Rule]) -> Result<Value> {
    let input = graph.input;
    let clock = text(&input["clock"])?;
    let now = int(&input["now"])?;
    let mut s = Settlement {
        graph,
        clock,
        now,
        ticks: vec![],
        watchers: vec![],
        handlers: BTreeMap::new(),
        remainders: object(&input["program_remainders"])?.clone(),
        watched: object(&input["program_watches"])?.clone(),
        pending: BTreeMap::new(),
        dirty: BTreeSet::new(),
        events: vec![],
        queued: 0,
        writes_left: budget(input, "writes", 100_000),
        event_limit: budget(input, "events", 8192),
        fanout: budget(input, "fanout", 1024),
        deltas: budget(input, "delta", 64),
    };
    for event in array(&input["program_pending"])? {
        let at = int(&event["at"])?;
        if at <= now || event["clock"] != clock {
            return Err("stale queued event".into());
        }
        s.pending.entry(at).or_default().push(event.clone());
        s.queued += 1;
        if s.queued > s.event_limit {
            return Err("queue budget exceeded".into());
        }
    }
    for r in rules.iter().filter(|r| r.clock == clock) {
        for &node in s.graph.nodes_of(r) {
            s.graph.spend(1)?;
            let group = match r.trigger.as_str() {
                "tick" => &mut s.ticks,
                "event" => s.handlers.entry(&r.event).or_default(),
                "changed" => &mut s.watchers,
                _ => return Err("invalid trigger".into()),
            };
            group.push((r, node));
        }
    }
    if input["incoming"].is_null() {
        s.advance(int(&input["until"])?, boolean(&input["reference"])?)
            .map_err(|e| format!("{clock} at {}: {e}", s.now))?;
    } else {
        s.react(array(&input["incoming"])?.clone(), false)?;
    }
    let pending: Vec<_> = s.pending.into_values().flatten().collect();
    let writes: Vec<_> = s
        .dirty
        .into_iter()
        .map(|(node, key)| (node, key, &s.graph.props[node][key]))
        .collect();
    Ok(
        json!({"now":s.now,"events":s.events,"result":{"writes":writes,"program_pending":pending,
        "program_remainders":s.remainders,"program_watches":s.watched}}),
    )
}

impl<'a> Settlement<'a> {
    fn ident(&self, r: &'a Rule, node: &'a str) -> Ident<'a> {
        (&r.id, node, self.graph.generation(node))
    }

    fn can_skip(&self) -> bool {
        let mut fields = BTreeSet::new();
        self.watchers.is_empty()
            && self.ticks.iter().all(|(r, node)| {
                let [c] = r.changes.as_slice() else {
                    return false;
                };
                r.emits.is_empty()
                    && r.guard == true
                    && c.op == "linear"
                    && c.value[0].is_i64()
                    && fields.insert((node, &c.key))
                    && r.thresholds.iter().all(|t| t.0 == c.key)
            })
    }

    // For autonomous, disjoint flows, exclude both the first crossing tick and first due event.
    fn quiet_ticks(&self, until: i64) -> Result<i64> {
        self.graph.spend(self.pending.len())?;
        let next = self.pending.keys().next().copied().unwrap_or(until + 1);
        let mut span = (until - self.now).min(next - self.now - 1) as i128;
        for &(r, node) in &self.ticks {
            self.graph.spend(1 + r.thresholds.len())?;
            let c = &r.changes[0];
            let numerator = int(&c.value[0])?;
            if numerator == 0 {
                continue;
            }
            let old = int(&self.graph.props[node][&c.key])?;
            let Flow { p, q, rem, .. } =
                Flow::new(&self.remainders, self.ident(r, node), c, numerator)?;
            for (_, up, level, _) in &r.thresholds {
                if *up && p > 0 && old < *level && *level <= c.maximum
                    || !up && p < 0 && old > *level && *level >= c.minimum
                {
                    let distance = (old as i128 - *level as i128).abs();
                    span = span.min((distance * q - rem - 1) / p.abs());
                }
            }
        }
        Ok(span as i64)
    }

    fn pulse(&self) -> Vec<Job<'a>> {
        self.ticks
            .iter()
            .map(|&(r, n)| (r, n, Cause::default()))
            .collect()
    }

    fn advance(&mut self, until: i64, reference: bool) -> Result<()> {
        if self.now < 0 || self.now > until {
            return Err("clock cannot move backwards".into());
        }
        let bulk = !reference && self.can_skip();
        while self.now < until {
            self.graph.spend(1)?;
            let span = if bulk { self.quiet_ticks(until)? } else { 0 };
            if span > 0 {
                self.now += span;
                if !self.ticks.is_empty() {
                    self.batch(self.pulse(), &mut Cache::default(), span)?;
                }
                continue;
            }
            self.now += 1;
            let mut due = self.pending.remove(&self.now).unwrap_or_default();
            self.queued -= due.len();
            due.retain(|e| {
                e["source"]
                    .as_str()
                    .and_then(|s| s.strip_prefix("node:"))
                    .is_some_and(|node| {
                        self.graph.props.contains_key(node)
                            && self.graph.generation(node) == &e["generation"]
                    })
            });
            self.events.extend(due.iter().cloned());
            if self.react(due, true)? {
                break;
            }
        }
        Ok(())
    }

    fn observe(&mut self, cache: &mut Cache, cause: Cause) -> Result<Vec<Job<'a>>> {
        let mut current = Map::new();
        let mut fired = vec![];
        for &(r, node) in &self.watchers {
            let key = encode(&self.ident(r, node))?;
            let value = Frame::new(&self.graph, cache, r, node).root(&r.watch)?;
            let previous = self.watched.get(&key).unwrap_or(&value);
            if r.transition != "any" {
                boolean(previous)?;
                boolean(&value)?;
            }
            if previous != &value && (r.transition == "any" || value == (r.transition == "rises")) {
                let fact = digest(&(&key, previous, &value, &cause.1))?;
                fired.push((r, node, Cause(cause.0.clone(), fact)));
            }
            current.insert(key, value);
        }
        self.watched = current;
        Ok(fired)
    }

    fn emit(
        &mut self,
        job: &Job<'a>,
        item: &Value,
        site: (&str, usize),
        produced: &mut Vec<Value>,
    ) -> Result<()> {
        let (r, node, cause) = job;
        let at = self.now + item.get("after").map(int).transpose()?.unwrap_or(0);
        if at > LIMIT {
            return Err(OVERFLOW.into());
        }
        let ident = self.ident(r, node);
        let id = digest(&(self.clock, self.now, ident, site, cause))?;
        let mut event = json!({"type":item["type"],"at":at,"clock":self.clock,"source":format!("node:{node}"),
            "program":r.id,"generation":ident.2,"id":id});
        if !cause.0.is_empty() {
            self.graph.spend(cause.0.len())?;
            event["parents"] = json!(cause.0);
        }
        if item["decision"] == true {
            event["decision"] = true.into();
            event["reason"] = item.get("reason").unwrap_or(&item["type"]).clone();
        }
        if at == self.now {
            produced.push(event)
        } else {
            self.pending.entry(at).or_default().push(event);
            self.queued += 1;
        }
        if produced.len() + self.events.len() + self.queued > self.event_limit {
            return Err("event budget exceeded".into());
        }
        Ok(())
    }

    fn batch(
        &mut self,
        jobs: Vec<Job<'a>>,
        cache: &mut Cache,
        ticks: i64,
    ) -> Result<(bool, Vec<Value>, Cause)> {
        let mut proposals: BTreeMap<(&str, &str), Vec<Proposal>> = BTreeMap::new();
        let mut effects = vec![];
        for (r, node, cause) in jobs {
            self.graph.spend(1)?;
            let mut frame = Frame::new(&self.graph, cache, r, node);
            if !boolean(&frame.root(&r.guard)?)? {
                continue;
            }
            let site = effects.len();
            effects.push((r, node, cause));
            for c in &r.changes {
                self.writes_left = self
                    .writes_left
                    .checked_sub(1)
                    .ok_or("write budget exceeded")?;
                let old = &self.graph.props[node][&c.key];
                valid(old)?;
                let value = if c.op == "linear" {
                    let p = int(&frame.root(&c.value[0])?)?;
                    let ident = self.ident(r, node);
                    writes::linear(&mut self.remainders, ident, c, int(old)?, p, ticks)?
                } else {
                    frame.root(&c.value)?
                };
                proposals
                    .entry((node, &c.key))
                    .or_default()
                    .push((c, value, site));
            }
        }
        // Only after all guards and RHS expressions read the same snapshot.
        let mut previous = BTreeMap::new();
        let mut losers = BTreeSet::new();
        for ((node, key), writes) in proposals {
            let props = self.graph.props.get_mut(node).ok_or("missing node")?;
            let v = writes::merge(&props[key], &writes, &mut losers)?;
            if props[key] != v {
                previous.insert((node, key), std::mem::replace(&mut props[key], v));
                self.dirty.insert((node, key));
            }
        }
        let mut produced = vec![];
        let mut causes = vec![];
        for (site, job @ (r, node, cause)) in effects.iter().enumerate() {
            if losers.contains(&site) {
                continue;
            }
            if !self.watchers.is_empty()
                && r.changes
                    .iter()
                    .any(|c| previous.contains_key(&(*node, c.key.as_str())))
            {
                causes.push((self.ident(r, node), cause));
            }
            for (i, item) in r.emits.iter().enumerate() {
                self.emit(job, item, ("emit", i), &mut produced)?;
            }
            for (i, (key, up, level, item)) in r.thresholds.iter().enumerate() {
                self.graph.spend(1)?;
                let new = int(&self.graph.props[node][key])?;
                let old = previous
                    .get(&(*node, key.as_str()))
                    .map(int)
                    .transpose()?
                    .unwrap_or(new);
                if *up && old < *level && *level <= new || !up && old > *level && *level >= new {
                    self.emit(job, item, ("threshold", i), &mut produced)?;
                }
            }
        }
        let mut seen = BTreeSet::new();
        let parents = causes
            .iter()
            .flat_map(|(_, cause)| &cause.0)
            .filter(|p| seen.insert(*p))
            .cloned()
            .collect();
        let change = if causes.is_empty() {
            String::new()
        } else {
            digest(&causes)?
        };
        Ok((!previous.is_empty(), produced, Cause(parents, change)))
    }

    fn react(&mut self, mut incoming: Vec<Value>, pulse: bool) -> Result<bool> {
        let mut decision = incoming.iter().any(|e| e["decision"] == true);
        let mut cache = Cache::default();
        let mut jobs = if pulse { self.pulse() } else { vec![] };
        jobs.extend(self.observe(&mut cache, Cause::default())?);
        let mut seen = BTreeSet::new();
        for delta in 0..self.deltas {
            for event in &incoming {
                if let Some(handlers) = self.handlers.get(text(&event["type"])?) {
                    for &(r, node) in handlers {
                        self.graph.spend(1)?;
                        jobs.push((
                            r,
                            node,
                            Cause(vec![text(&event["id"])?.to_owned()], String::new()),
                        ));
                        if jobs.len() > self.fanout {
                            return Err("trigger fanout exceeded".into());
                        }
                    }
                }
            }
            if jobs.is_empty() {
                return Ok(decision);
            }
            jobs.sort_by_key(|(r, n, _)| (&r.id, *n));
            if delta > 0 {
                self.graph.spend(self.graph.props.len() + jobs.len())?;
                let sites: Vec<_> = jobs.iter().map(|(r, node, _)| (&r.id, node)).collect();
                if !seen.insert(digest(&(&self.graph.props, sites))?) {
                    return Err(format!("oscillation at delta {delta}"));
                }
            }
            let (changed, produced, cause) = self.batch(jobs, &mut cache, 1)?;
            if produced.len() > self.fanout {
                return Err("event fanout exceeded".into());
            }
            incoming = produced;
            self.events.extend(incoming.iter().cloned());
            decision |= incoming.iter().any(|e| e["decision"] == true);
            jobs = if changed {
                cache.values.clear();
                self.observe(&mut cache, cause)?
            } else {
                vec![]
            };
            if jobs.is_empty() && incoming.is_empty() {
                return Ok(decision);
            }
        }
        Err("delta budget exceeded".into())
    }
}
