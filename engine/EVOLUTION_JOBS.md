# Evolution jobs

`domains/evolution_jobs.py` implements a bounded subset of [Orthogonal Worlds](ORTHOGONAL_WORLDS.md)
sections 5.2, 5.4.1 and 5.7. It owns only `runtime['jobs']`. It needs no database,
service, package code or mutable random stream. Run the standalone tests from the root:

```sh
python3 -B -m unittest -v engine.test_evolution_jobs
```

## Adapter contract

1. `initialize(runtime, spec)` validates and copies `domains.jobs` (or `{}`) once.
   Supply `seed` (integer), `times` (clock to integer), `facets` (bare id to
   `actor`, `layer`, optional positive `generation`, default 1), and `active`
   (bare id). If `layers` is present, its clock assignments are authoritative.
   The action dispatch index is `runtime['jobs']['actions']`, keyed by qualified type.
2. After advancing the main clock to the **actual** endpoint, call
   `advance(runtime, clock, until)`. Jobs settle `(jobs.last[clock], until]`,
   including off-screen work. The adapter must stop at any external decision
   boundary first. Jobs never write `times` or advance another clock.
3. Call `act(runtime, clock, now, actions)` for a consecutive list of job actions
   at the settled endpoint. Each action and its immediate effects finish before
   the next action. No time passes. For clockless rolls pass `clock=None, now=0`;
   `at=0` is then an adapter placeholder, not a physical time.

Both settlement calls return a list of dictionaries in execution order. Each has
`type` (qualified), `at`, `source` (bare facet), `action` (intent id), `rule`
(action type), and `status`. The adapter owns event IDs, clock labels, visibility,
history, cross-system ordering and publication. These are internal receipts, not
public messages. On `ValueError` discard the **entire working runtime**, including
earlier advances and actions. A `denied` result is an ordinary event, not an exception.

## Example plan

This assumes `demo.Sleep` uses `demo.Dream`, initially 0, and has facets `sleeper`
and `rival`. `schedule` is inside `jobs`, separate from the adapter's delivery queue.

```yaml
domains:
  jobs:
    resources:
      demo.Apple:
        layer: demo.Sleep
        clock: demo.Dream
        kind: stock
        stock: 1
        policy: lottery
      demo.Tool:
        layer: demo.Sleep
        clock: demo.Dream
        kind: tool
        materials: 20
        policy: queue
        release: on_free
        timeout: 15
        cancel: true
    actions:
      demo.Take: {op: claim, resource: demo.Apple, amount: 1, automatic: true}
      demo.Fix:
        op: start
        facet: sleeper
        resource: demo.Tool
        duration: 10
        cost: 1
        release_on_pause: true
        refund_unused: true
        emit: demo.Repaired
      demo.Pause: {op: pause, resource: demo.Tool, facet: sleeper}
      demo.Resume: {op: resume, resource: demo.Tool, facet: sleeper}
      demo.Cancel: {op: cancel, resource: demo.Tool, facet: sleeper}
      demo.Die: {op: roll, facet: sleeper, layer: demo.Sleep, clock: demo.Dream, low: 1, high: 6}
    schedule:
      - {at: 1, actor: sleeper, type: demo.Take, id: take}
      - {at: 1, actor: rival, type: demo.Take, id: take}
      - {at: 4, actor: sleeper, type: demo.Pause, id: blackout, params: {job: work}}
```

At 0 submit `{"id":"work","type":"demo.Fix","roles":{"actor":"node:sleeper"},"params":{}}`.
Advance to 24. The apple changed hands at 1, and `work` paused at 4 with progress
4, paid 4 and reserved 6. Submit
`{"id":"again","type":"demo.Resume","roles":{"actor":"node:sleeper"},"params":{"job":"work"}}`.
Advancing to 30 now emits exactly one `demo.Repaired` with `paid: 10`.

## Authorization and addresses

- Requests require exactly `id`, `type`, `roles` and optional `params`. Only
  `roles: {actor: 'node:<active>'}` is accepted. Controls require `params.job`
  naming that facet's original start id; other params must be empty. Quantities,
  durations, scores, event types and opponents cannot be supplied by the player.
- `facet` restricts a type to that facet and lets the adapter list it in that
  facet's view. Omission allows any active facet in the same layer. `automatic: true`
  instead makes a type schedule-only. Only the locked schedule can act for NPCs;
  it can also use ordinary types subject to their facet binding. Entries must be
  strictly in the future. Resume always requires an explicit endpoint action.
- Intent ids and facet ids match `[a-z][a-z0-9_-]{0,47}`. Ids are stable per facet,
  **not** per turn. Each new attempt needs a fresh id. Exact retries return no new
  events or effects, conflicting reuse fails, and scheduled ids are reserved at
  initialization. The `seen` index survives JSON reloads and grows with intent count.
- `draw(seed, domain, rule, bindings, tick, trigger, site, index, low, high)` returns
  `{algorithm, digest, result}`. `jobs.sha256/1` encodes the first eight arguments
  preceded by the algorithm as one list. Each value uses a one-byte tag (`s` UTF-8,
  `i` decimal ASCII, `n` empty null, `l` concatenated ordered elements), an eight-byte
  big-endian byte length and the payload. The digest is SHA-256 hex of that key.
  Hash the key followed by the encoded local retry integer starting at 0. Reject
  unsigned 256-bit samples at or above the largest multiple of interval width not
  exceeding `2**256`; map the rest by modulo into inclusive `[low, high]`.
- Bindings are ordered `[role, ref, generation]` triples. A roll uses layer, action
  type, actor binding, local tick (null without a clock), `facet:id`, `roll`, 0.
  A lottery uses the resource name, resource and eligible actor generations, and
  a digest of canonically ordered candidate ids, types and amounts. Only the winner
  carries the shared draw receipt. Neither path uses an adapter event serial.

## Arbitration and activities

Same-tick scheduled claims and starts compete per resource. Serial endpoint actions
never join these groups. A stock resource debits `stock` and credits `holdings[facet]`;
a tool has one `holder` and local `materials` (default 0). Generations default to 1.
If all eligible requests fit, all win. Otherwise:

| `policy` | Required configuration and behavior |
| --- | --- |
| `priority` | `scores` maps facet ids to locked integer scores (missing = 0). Highest fitting score wins. `tie`: `id`, `lottery` or `deny_all`. |
| `lottery` | One addressed draw among fitting contenders if more than one is eligible. |
| `deny_all` | No grant on contention. |
| `proportional` | Stock only, `tie: id`. Allocate integer floors, then largest remainders, breaking equal remainders by ascending `facet:id`. |
| `queue` | Tool only. Requires `release: on_free`, positive `timeout`, `cancel: true` and a cancel action. FIFO by registration tick and insertion order; simultaneous registrations use ascending `facet:id`. |

Non-proportional oversubscribed groups select at most one winner. Zero grants are
`denied` or `queued`; positive grants are `partial` or `granted`. Event types default
to `jobs.Granted`, `jobs.Denied`, etc. Optional `emit` replaces the type only for
a full claim, completed activity or roll. A queued start is not an activity yet.
It can be cancelled; expiry wins over acquisition at the same tick. A released
tool serves existing waiters before new starts. No polling or retry loop runs on idle ticks.

`start` requires positive `duration`, nonnegative per-tick `cost` and both policy
booleans. Grant reserves `duration * cost` from that tool's free materials. Only
running intervals convert the reservation into `paid`. Cancellation returns only
the unused reservation when `refund_unused` is true; otherwise it is forfeited.
Pausing can release the tool but keeps the reservation. A busy resume is denied
without changing progress; retry with a new id once free.

At each boundary settle work first, then scheduled cancellation before pause,
then recheck completions, expire/wake queues and arbitrate new starts/claims.
`activities[facet:id]` holds identity, resource generation, progress, last tick,
costs, revision and a single replaceable `due`. Pause removes the deadline; resume
revalidates ownership and sets a new one for the remaining work. If no work remains,
resume completes immediately. Terminal activities leave the live index. A stale
scheduled interrupt with no target is inert. **Only a scheduled interrupt** can
preempt completion on its last tick; endpoint actions run after `advance` returns.

## Limits

One resource per intent, one tool slot per resource, static scores, fixed integer
rates, and one-shot scheduled interrupts only. Materials and holdings are jobs-local,
not native inventory. A product is a completion event, not an implicit graph write.
There are no external graph subscriptions, automatic decisions, generation migrations
or multi-resource transactions here. Stale actor or resource generations fail closed.
The host must protect locked state, compose external effects and enforce aggregate
step/storage limits. Use a real clock for everything except `roll`.

Safe integer magnitude is `2**53-1` (seed up to 256 bits); intermediate proportional
arithmetic is exact. Limits: 256 resources, 256 action types, 1024 scheduled entries,
1024 waiters per tool, 32 endpoint actions per call, 4096 returned events per call
and 64 rejection samples per draw. Exceeding a limit fails the request.
