# Graph programs: `story.graph/1`

`compiler/evolution.py` lowers pinned declarations into local effects. `runtime/evolution.py`
settles them through the kernel's named `program` command, scalar evaluator, reducers and Counter.
`compiler/evolution_scopes.py` assembles the clock scopes and delayed signal ports. The host
binds a turn-local session, checks both channel rights at send and delivery, and records only
the locked message in the native queue. No grant, projection ticket or kernel handle is saved.
The two design examples work as written with a `clock` on the tick rule. This document specifies
the additional declaration shapes used for queries, merge policies and reactions. No callbacks,
package imports, background scheduler, save access or dependency on the story CLI.

## Trusted host contract

```python
from runtime.evolution import validate, derive, advance

validate(programs, bindings, graph)                 # None or ValueError
outputs = derive(programs, bindings, scoped_graph)   # {bare_node_id: {qualified_slot: value}}
events = advance(runtime, graph, clock, until, reference=False)
actual_until = runtime['times'][clock]
```

`programs` maps qualified resource IDs to the **data** of `core.GraphProgram` resources,
not their wrappers. `bindings` maps each declared output slot to exactly one supplying program ID.
Multiple providers may be loaded; only the bound output is read. Supply only active effect programs.
Check duplicate keys before constructing dictionaries. Names of resources, types, slots, clocks
and event types use `package.Name`. Version and resource locking belong to the host.

`graph` has `nodes` and `edges` maps keyed by bare IDs. Each record has `type` and `properties`.
Edges have `source` and `target` references of the form `node:id`. Only enabled node-to-node
edges with both endpoints in scope participate. `enabled` defaults to true. Node `generation`
defaults to 0; supply a different integer or string on reuse of an ID. Optional edge
`source_generation` / `target_generation` prevent stale edges from matching replacements.

`validate` checks declarations, dependencies, policies and the initial derived projection.
`derive` returns only nodes with bound outputs. Both are read-only. Supply the **complete,
authorized subgraph** for reads; neither API takes a clock. An incomplete query window must
not be passed as an empty graph. `complete: false` or `authorized: false` on the graph fails.
Without type metadata, property existence and runtime value checks occur when accessed.

`runtime` contains `programs`, `bindings`, `times` (clock ID to nonnegative absolute tick),
`owners` (bare node ID to clock ID) and optionally `seed` (unused). `advance` restricts both
selection and traversal to `owners[id] == clock`; other and unowned nodes are excluded.
It processes `(times[clock], until]`, **not** a duration. It updates the clock even when no
rules match. It mutates only the selected nodes' ordinary properties, the named clock and
these JSON-compatible, clock-local maps when needed:

| Key | Persistent fact |
| --- | --- |
| `program_remainders` | Fractional flows by rule, instance, generation, field and direction |
| `program_watches` | Last stable watched values by rule and instance generation |
| `program_pending` | Future local event deliveries in due order |

Keep these with the working graph across calls, reloads, forks and undo. Do not edit them as
inputs. A failed call raises `ValueError` without publishing partial ticks, writes or events.
The caller owns the outer transaction. Bound the request by the earliest external task or
input, and check the returned decisions **even at the requested endpoint**. Action guards,
external scheduling, bridges, permissions, ledger operations, competition, activities,
random draws, and Step publication are outside this module.

## Providers and expressions

```yaml
id: attention.Weight
type: core.GraphProgram
data:
  ir: story.graph/1
  select: {body: matter.Body}
  let:
    n: {op: count_distinct, from: body, incoming: attention.Observes, by: source}
  derive:
    matter.effectiveMass:
      op: mul
      args: [{get: body.baseMass}, {op: add, args: [1, {get: n}]}]
```

Bind with `{matter.effectiveMass: attention.Weight}`. Each program selects **one** node
alias by exact type, once per matching instance. `source`, `target`, `edge`, and `let` are
reserved aliases. `let` is an optional map of named expressions. Derived slots and locals
can refer forward; cycles are invalid. Read properties with `{get: alias.key}`, locals
with `{get: n}`, and bound slots with `{get: matter.effectiveMass}` or
`{get: body.matter.effectiveMass}`. An exact slot name takes precedence over an alias path.
Slot caches live for one immutable snapshot. Changes never write derived slots.

Values are exact integers in the smallest unit, booleans, strings, or lists of strings
for sets. Floats, nulls, arbitrary objects, structural graph fields and Python expressions
are not operands. Use `{op: name, args: [...]}`:

| Operators | Arguments |
| --- | --- |
| `add`, `sub`, `mul`, `min`, `max` | two integers |
| `lt`, `le`, `gt`, `ge` | two integers |
| `eq`, `ne` | two values of the same type |
| `and`, `or`, `not` | two booleans, or one for `not` |
| `if` | boolean, true branch, false branch; evaluates only the selected branch |

Optional `graph.node_types` and `graph.edge_types` entries can supply `fields` metadata
(`type`, `unit`, `audience`, `merge`, `readonly`, `managed`, `protected`) and edge endpoint
types. Known `core.Integer`, `core.Boolean` and `core.Text` types and declared units are
checked; incompatible units and multiplication of two dimensioned values are rejected.
Constants use the surrounding unit. No implicit conversions. Hidden, self, private or explicitly
unauthorized fields are rejected. The host must validate registry types, unit normalization,
capabilities, disclosure, protected fields and overlapping legacy writers before supplying
ordinary facts; the evaluator cannot infer missing schema or authorization from bare values.

### Bounded queries

Each query takes `from` (bound node alias), exactly one of `incoming` / `outgoing` (edge
type), and optional boolean `where`. Each hop binds `source`, `target` and `edge` for the
predicate and projection. Nest a finite query from `source` or `target` for another hop.
The original selected alias remains available. There is no wildcard or recursive traversal.

```yaml
let:
  empty: {op: not_exists, from: room, incoming: space.At, where: {get: source.present}}
  load: {op: sum, from: room, incoming: space.At, field: source.mass}
  peak: {op: max, from: room, outgoing: space.Path, value: {get: edge.cost}, empty: 0}
```

`exists` and `not_exists` return booleans. `count_distinct` requires `by: source`, `target`
or `edge`. Parallel edges from one active source count once with `by: source`.
`sum`, `min`, `max` take exactly one integer projection (`field` path or `value` expression).
Parallel edges contribute separately. Empty counts and sums are zero; `min` and `max`
require an explicit `empty` expression evaluated in the outer scope.

## Tick programs

```yaml
id: candle.Burn
type: core.GraphProgram
data:
  ir: story.graph/1
  select: {candle: candle.Candle}
  clock: demo.Dream
  trigger: tick
  evolution: {field: candle.fuel, op: linear, rate: -1, minimum: 0}
  thresholds:
    - {crosses_down: 0, emit: candle.Extinguished}
```

Effect programs take `clock`, `trigger`, optional `let` and boolean `when`, and at least
one of `changes`, `evolution`, `thresholds` or `emit`. They do not also declare `derive`.
Effects target the selected node. The following are **data** examples for two subscribers:

```yaml
ir: story.graph/1
select: {light: demo.Light}
clock: demo.Dream
trigger: {event: candle.Extinguished}
changes: {light.lit: false}
emit: {type: demo.Dark, decision: true, reason: Choose another light}
```

```yaml
ir: story.graph/1
select: {room: space.Room}
clock: demo.Dream
trigger: changed
changed: {op: not_exists, from: room, incoming: space.At, where: {get: source.present}}
transition: rises
changes: {room.lit: false}
```

`tick` runs once in the first delta of each tick. `event` broadcasts a matching local event
once per binding, **not** once per event type. `changed` watches a path or expression once
per binding. Compare after a complete merge, never between individual proposals. The initial
value is a baseline. `transition` is `any` (default), `rises` (false to true), or `falls`
(true to false). Same-value writes do not wake observers. Between calls the next advancing
tick compares the graph to the last stable baseline, including removed or retargeted edges.
Queries alone never trigger a reaction. Both `trigger: {changed: ...}` and `trigger: changed`
with a sibling `changed` are accepted; likewise for `event`.

### Changes and conflicts

`changes: {alias.field: expression}` is shorthand for assignments. The list form supports
other operations. Declare one consistent field policy in the type or in the program's
`merge` map; it applies to **all** writers of that clock, type and field, not just that rule.

```yaml
merge: {body.speed: sum}
changes:
  - {field: body.speed, op: add, value: -3}
```

| Policy | Change operations and result |
| --- | --- |
| `exclusive` (default) | One `set` (default), `add`, `multiply`, `union` or linear flow. Multiple proposals fail. |
| `sum` | `add` or unclamped linear increments, summed then applied once to the old value. |
| `multiply` | `multiply` factors applied once to the old value. |
| `min`, `max` | Extremum of integer `set` candidates. |
| `union` | Sorted distinct union of string-list `set` or `union` candidates. |
| `priority` | `set` with integer `priority` (default 0); highest wins. Unequal values tied at the top fail. |

Include the old value explicitly to retain it for candidate strategies. No declaration-order
tie breaking. A priority loser does not emit success events. Targets are existing, flat,
ordinary properties. One program cannot write the same field twice. Simultaneous exclusive
tick writers or subscribers to the same event are rejected statically; dynamic collisions
also fail. All guards and proposals within a delta read the same pre-state.

### Rates and boundaries

`evolution` is tick-only. `linear` takes an integer expression, a signed string such as
`"-1/100"`, `{p: -1, q: 100}` or `{numerator: -1, denominator: 100}`. The numerator can be
an expression. Denominators are positive literal integers. Reduce the fraction, then use
`divmod(remainder + ticks * abs(p), q)` and apply the sign to the whole units. Changing
denominators must preserve the previous fraction exactly. Pausing does not discard it.
`minimum` and `maximum` explicitly clamp a flow and remove unmet debt at that boundary.
Unclamped overflow fails. Reusing an ID with a new generation starts a new flow.

Each threshold specifies `crosses_down: k` (`old > k >= new`) or `crosses_up: k`
(`old < k <= new`) on the merged result of that batch. `field` defaults to the evolution
field. Staying at the boundary does not fire again. Supply `emit` as below; `decision`,
`reason` and `after` may also be siblings of a threshold's `emit`.

### Events and execution order

`emit` is a qualified name, a record `{type: demo.Alarm, decision: true, reason: Wake}`,
or an ordered list of either. `reason` defaults to the type for decisions. Positive integer
`after` schedules a local event for that many ticks later; absent means next delta. A stale
source generation cannot deliver to a replacement. Due events are included before the
first batch; subsequent events are appended in causal order. Within a batch the order is
program ID, node ID, incoming event order, then declaration site. Do not resort by type.

Returned records contain `type`, absolute `at`, `clock`, `source: node:<id>`, `generation`,
`program` and stable `id`, plus `parents` for event ancestry and `decision: true, reason`
when requested. Preserve or consistently remap IDs and their references in the adapter.
All immediate consequences settle before stopping at a decision. The evaluator does not
store the player's pending answer or run endpoint actions.

`reference=True` steps every tick. The default skips only provably quiet prefixes of
independent constant linear flows (or idle clocks), stopping **before** the earliest
crossing or local delivery. Recompute the boundary from current values and remainders
after every interruption or edit. Dynamic rates, guards, changed subscriptions and other
observable intermediate work fall back to stepping. Both paths use the same merge logic.

## Limits and verification

Integers are bounded by `2**53 - 1` in magnitude. Limits include 256 programs, 4096 nodes,
16384 edges, 24 expression levels, 16384 checked expression nodes, and 64 effects per rule.
A call has 1,000,000 work units, 100,000 proposed writes and 8192 returned or pending events.
Immediate processing is bounded by 64 deltas per tick and 1024 event fanout per batch.
Unconditional instantaneous event cycles are rejected at validation; repeated equivalent
work and state, budget exhaustion, invalid values and conflicts fail the entire call.
No truncated aggregate or partially advanced clock is returned.

Run the in-memory suite from the repository root:

```sh
PYTHONPATH=engine python3 -B -m unittest -v test_evolution_program
```
