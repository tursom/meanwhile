use super::*;
use std::cmp::Reverse;

struct Request {
    q: Intent,
    amount: i64,
    grant: i64,
}

// Requests are already in canonical facet:id order. Use their indices to
// break ties, not input order or the iteration order of a hash table.
fn allocate(
    seed: &Value,
    name: &str,
    r: &Resource,
    now: i64,
    requests: &mut [Request],
) -> Result<Option<Value>> {
    let (available, options) = match &r.state {
        State::Tool(t) => (i64::from(t.holder.is_none()), &t.options),
        State::Stock { stock, options, .. } => (amount(*stock)?, options),
    };
    let mut policy = r.policy.as_str();
    let total: i128 = requests.iter().map(|x| x.amount as i128).sum();
    if total <= available as i128 {
        for x in requests {
            x.grant = x.amount;
        }
        return Ok(None);
    }
    if available == 0 || policy == "deny_all" {
        return Ok(None);
    }
    if policy == "proportional" {
        let mut extra = available;
        let mut ranked = Vec::new();
        for (i, x) in requests.iter_mut().enumerate() {
            let product = x.amount as i128 * available as i128;
            x.grant = (product / total) as i64;
            extra -= x.grant;
            ranked.push((Reverse(product % total), i));
        }
        ranked.sort_unstable();
        for (_, i) in ranked.into_iter().take(extra as usize) {
            requests[i].grant += 1;
        }
        return Ok(None);
    }
    let mut pool: Vec<_> = requests
        .iter_mut()
        .filter(|x| x.amount <= available)
        .collect();
    if pool.is_empty() {
        return Ok(None);
    }
    if policy == "priority" {
        let scores = options.get("scores").ok_or("priority tie")?;
        let score = |x: &Request| scores[&x.q.actor].as_i64().unwrap_or(0);
        let best = pool.iter().map(|x| score(x)).max().unwrap();
        pool.retain(|x| score(x) == best);
        policy = options
            .get("tie")
            .and_then(Value::as_str)
            .ok_or("priority tie")?;
    }
    if pool.len() > 1 && policy == "deny_all" {
        return Ok(None);
    }
    if pool.len() > 1 && policy == "lottery" {
        let mut bindings = vec![json!(["resource", name, r.generation])];
        bindings.extend(pool.iter().map(|x| x.q.binding()));
        let candidates = Value::Array(
            pool.iter()
                .map(|x| json!([x.q.key(), x.q.rule, x.amount]))
                .collect(),
        );
        let receipt = draw::draw(
            &json!({"seed":seed,"domain":r.layer,"rule":name,"bindings":bindings,
            "tick":now,"trigger":draw::digest(&candidates)?,"site":"winner","index":0,"low":0,"high":pool.len()-1}),
        )?;
        let winner = receipt["result"].as_u64().unwrap() as usize;
        pool[winner].grant = pool[winner].amount;
        return Ok(Some(receipt));
    }
    pool[0].grant = pool[0].amount;
    Ok(None)
}

impl Context<'_> {
    pub(super) fn compete(
        &mut self,
        name: &str,
        r: &mut Resource,
        now: i64,
        group: Vec<Intent>,
    ) -> Result<()> {
        let mut requests = Vec::new();
        for q in group {
            self.validate(&q, r)?;
            let d = &self.actions[&q.rule];
            if let State::Tool(t) = &r.state {
                if activity::reserve(d)? > t.materials {
                    self.events
                        .push(q.event(now, "denied", json!({"reason":"materials"})));
                    continue;
                }
            }
            let amount = d.get("amount").map(|n| int(n, 1)).transpose()?.unwrap_or(1);
            requests.push(Request {
                q,
                amount,
                grant: 0,
            });
        }
        let mut receipt = allocate(self.seed, name, r, now, &mut requests)?;
        for Request { q, amount, grant } in requests {
            let d = &self.actions[&q.rule];
            let mut e = match &mut r.state {
                State::Tool(t) if grant == 0 && r.policy == "queue" => {
                    let expires = add(now, int(t.options.get("timeout").ok_or(RANGE)?, 1)?)?;
                    check(t.queue.len() < 1024, "queue budget")?;
                    let e = q.event(now, "queued", json!({"expires":expires}));
                    t.queue.push_back(Waiting {
                        q,
                        registered: now,
                        expires,
                    });
                    e
                }
                _ if grant == 0 => q.event(now, "denied", json!({"reason":"unavailable"})),
                State::Tool(t) => t.start(q, d, now)?,
                State::Stock {
                    stock, holdings, ..
                } => {
                    *stock -= grant;
                    let held = holdings.entry(q.actor.clone()).or_default();
                    *held = add(*held, grant)?;
                    let data = json!({"amount":grant});
                    if grant == amount {
                        q.emitted(now, "granted", data, d)
                    } else {
                        q.event(now, "partial", data)
                    }
                }
            };
            e["resource"] = json!(name);
            if grant > 0 {
                if let Some(draw) = receipt.take() {
                    e["draw"] = draw;
                }
            }
            self.events.push(e);
        }
        Ok(())
    }
}
