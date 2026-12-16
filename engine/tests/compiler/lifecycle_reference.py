"""L3 reference vectors only. One already authorized local scope per instance.

Inputs are trusted fixtures, not story commands. Keep complete comparison evidence
for replay, but never consult it to answer a subject query or reconstruct a fact.
"""

from collections import Counter
from copy import deepcopy
from dataclasses import asdict, dataclass, field

from compiler import canonical
from runtime import transforms
from runtime.reducers import contribution_key, reduce_values


DAY = 1440
DETAIL, GIST, IMPRESSION, LOST = 3, 2, 1, 0


def check(condition, message):
    if not condition:
        raise ValueError(message)


@dataclass(frozen=True)
class Withdraw:
    receipt: str


@dataclass(frozen=True)
class Recall:
    seq: int


@dataclass(frozen=True)
class Speech:
    receipt: str
    at: int
    precision: str
    words: str | None
    person: str | None = None  # already resolved, generation-qualified local proxy
    topic: str | None = None
    retain_edge: bool = False
    priority: int = 0

    def selection(self):
        check(self.precision in ('self', 'clear', 'muffled'), 'invalid precision')
        if self.precision == 'muffled':
            check(self.words is self.person is self.topic is None and not self.retain_edge,
                  'ungranted speech evidence')
            return dict(details='听到模糊的人声。', edge={})
        check(type(self.words) is str and 0 < len(self.words) <= 240, 'invalid words')
        # No free-form summaries. Only this fixture's pre-authorized topic is supported.
        check(self.topic in (None, '房租'), 'unknown topic')
        check(not self.retain_edge or self.person, 'missing local proxy')
        own = self.precision == 'self'
        result = dict(details=('我说过' if own else '听到有人说') + f'：“{self.words}”',
                      edge={'familiar': True} if self.retain_edge else {})
        if self.topic:
            result['summary'] = '我提过房租。' if own else '听人提过房租。'
        return result


@dataclass
class Episode:
    seq: int
    at: int
    anchor: int
    person: str | None
    precision: str
    priority: int
    fields: dict
    base: int = 100
    stability: int = 8
    ceiling: int = DETAIL

    @property
    def stored(self):
        # Protected bytes still occupy capacity, even if no longer readable.
        if 'details' in self.fields:
            return DETAIL
        if 'summary' in self.fields:
            return GIST
        return IMPRESSION if self.fields['edge'] else LOST

    def strength(self, now):
        check(now >= self.anchor, 'clock regression')
        return max(0, self.base - (now - self.anchor) // (self.stability * DAY))

    def available(self, now):
        value = self.strength(now)
        level = min(self.ceiling, sum(value >= low for low in (1, 30, 70)))
        if level == GIST and 'summary' not in self.fields:
            level = IMPRESSION
        if level == IMPRESSION and not self.fields['edge']:
            level = LOST
        return level

    def project(self, now):
        level = self.available(now)
        if level < GIST:
            return None
        if level == GIST:
            text, fidelity = self.fields['summary'], 'gist'
        else:
            text = self.fields['details']
            fidelity = 'account' if self.precision == 'muffled' else 'verbatim'
        role = 'core.Participated' if self.precision == 'self' else 'core.Witnessed'
        return dict(event=f'spoken_{self.seq}', role=role, fidelity=fidelity, source='perceived', summary=text)

    def lower(self, scope, now, limit=DETAIL, *, pinned=False):
        self.ceiling = min(self.ceiling, limit)
        self.ceiling = self.available(now)
        if pinned or self.ceiling in (LOST, DETAIL):
            return
        mode = 'lossy_summary' if self.ceiling == GIST else 'edge_reduction'
        spec = dict(id='reduce', selector='episode', op='Collapse', mode=mode, conservation=[],
                    limits=dict(max_nodes=1, max_bytes=4096), policy=dict(target_type='stub'))
        self.fields = transforms.apply(spec, self.fields, scope=scope)


@dataclass(frozen=True)
class Confirm:
    receipt: str
    item: str
    person: str
    due: int | None = None
    expires: int | None = None


@dataclass(frozen=True)
class Decision:
    receipt: str
    item: str
    revision: int
    status: str


@dataclass
class Matter:
    seq: int
    evidence: Confirm
    support: set[int]
    status: str = 'open'
    revision: int = 1

    def pending(self, now):
        return self.status in ('open', 'disputed') and (self.evidence.expires is None or now < self.evidence.expires)

    def due(self, now):
        return self.evidence.due is not None and now >= self.evidence.due


@dataclass
class Ledger:
    scope: dict
    history: list = field(default_factory=list)
    receipts: dict = field(default_factory=dict)
    invalid: set = field(default_factory=set)

    def accept(self, event):
        # Receipt namespace is unique across this fixture's ordered input stream.
        key = contribution_key(dict(scope=self.scope, target=self.scope, slot='local', event='input',
                                    source=dict(receipt=event.receipt), rule=dict(id='l3', version=1), site='accept'))
        if isinstance(event, Withdraw):
            check(key in self.receipts, 'unknown contribution')
            seq = self.receipts[key]
            if seq in self.invalid:
                return None
            self.invalid.add(seq)
            return seq
        payload = canonical.canonical_bytes(dict(kind=type(event).__name__, data=asdict(event)))
        if key in self.receipts:
            check(self.history[self.receipts[key]] == payload, 'conflicting replay')
            return None
        seq = self.receipts[key] = len(self.history)
        self.history.append(payload)
        return seq


def window_start(now):
    return max(0, now // (30 * DAY) - 35) * 30


def display(rows, count, size):
    selected = []
    for row in rows[:count]:
        if len(canonical.canonical_bytes([*selected, row])) > size:
            break
        selected.append(row)
    return dict(rows=selected, complete=True, truncated=len(selected) != len(rows))


class Listener:
    """Slow, ordered reference. No page index, response cache or world history reads."""

    def __init__(self, subject, *, capacity=None):
        if capacity is not None:
            check(len(capacity) == 2 and all(type(n) is int and n >= 0 for n in capacity), 'invalid capacity')
        self.ledger = Ledger(dict(id=subject, gen=1))
        self.capacity = capacity
        self.now = 0
        self.episodes = {}
        self.days = Counter()
        self.corrections = {}
        self.matters = {}

    def step(self, now, events=(), *, keep_alive=(), keep_dormant=()):
        """Return a detached successor; any exception discards the whole batch."""
        check(type(now) is int and self.now <= now <= canonical.MAX_INT, 'invalid time')
        new = deepcopy(self)
        new.now = now
        new.days = Counter({k: n for k, n in new.days.items() if k[1] >= window_start(now)})
        for matter in new.matters.values():
            if matter.status in ('open', 'disputed') and not matter.pending(now):
                matter.status = 'expired'
                matter.revision += 1
        for seq in list(new.episodes):
            new._lower(seq, DETAIL, keep_alive, keep_dormant)
        new._fit(keep_alive, keep_dormant)
        recalled = set()
        for event in events:
            if isinstance(event, Recall):
                seq = event.seq
                check(seq in self.episodes and seq in new.episodes, 'not a live parent episode')
                row = new.episodes[seq]
                check(row.available(now) >= GIST, 'not recallable')
                if seq not in recalled:
                    row.base = min(100, row.strength(now) + 20)
                    row.stability = min(5000, row.stability + 4)
                    row.anchor = now
                    recalled.add(seq)
                continue
            seq = new.ledger.accept(event)
            if seq is None:
                continue
            if isinstance(event, Speech):
                check(type(event.at) is int and 0 <= event.at <= now, 'invalid occurrence minute')
                new.episodes[seq] = Episode(seq, event.at, event.at, event.person, event.precision,
                                            event.priority, event.selection())
                key = event.person, event.at // DAY
                if event.precision == 'clear' and event.person and key[1] >= window_start(now):
                    new.days[key] = reduce_values('sum', [new.days[key], 1])
                    new.corrections[seq] = key
                new._lower(seq, DETAIL, keep_alive, keep_dormant)
                new._fit(keep_alive, keep_dormant)
            elif isinstance(event, Withdraw):
                new.episodes.pop(seq, None)
                key = new.corrections.pop(seq, None)
                if key in new.days:
                    new.days[key] -= 1
                    if not new.days[key]:
                        del new.days[key]
                for matter in new.matters.values():
                    if seq in matter.support:
                        matter.status = 'unavailable'
                        matter.revision += 1
            elif isinstance(event, Confirm):
                check(event.item not in new.matters and (event.expires is None or now < event.expires),
                      'invalid confirmation')
                new.matters[event.item] = Matter(seq, event, {seq})
            elif isinstance(event, Decision):
                matter = new.matters.get(event.item)
                check(matter and event.revision == matter.revision and matter.pending(now)
                      and event.status in ('disputed', 'fulfilled', 'cancelled'), 'stale or unmatched evidence')
                matter.status = event.status
                matter.revision += 1
                matter.support.add(seq)
            else:
                raise ValueError('unknown local input')
        return new

    def _lower(self, seq, level, live, dormant):
        row = self.episodes[seq]
        row.lower(self.ledger.scope, self.now, level, pinned=seq in live)
        if row.ceiling == LOST and seq not in live:
            if seq in dormant:
                row.fields = {'edge': {}}
            else:
                del self.episodes[seq]

    def _fit(self, live, dormant):
        if self.capacity is None:
            return
        for level, limit in zip((DETAIL, GIST), self.capacity, strict=True):
            rows = [r for r in self.episodes.values() if r.stored == level]
            if len(rows) <= limit:
                continue
            ranked = sorted(rows, key=lambda r: (r.seq in live, r.priority, r.strength(self.now), r.at, r.seq),
                            reverse=True)
            for row in ranked[limit:]:
                check(row.seq not in live, 'protected capacity exceeded')
                self._lower(row.seq, level - 1, live, dormant)

    def view(self, now, *, people=(), limit=5):
        check(type(now) is int and self.now <= now <= canonical.MAX_INT and 1 <= limit <= 100,
              'invalid projection')
        people = set(people)
        visible = [(e, item) for e in self.episodes.values() if (item := e.project(now)) is not None]
        visible.sort(key=lambda pair: (pair[0].at, pair[0].seq))
        recent = [item for _, item in visible[-limit:]]
        ranked = sorted(((e.strength(now), e.at, e.seq, item) for e, item in visible[:-limit]
                         if e.person in people), reverse=True)
        count = Counter(p for p, day in self.days if p in people and day >= window_start(now))
        impressions = [dict(kind='heard_often') for p in sorted(count) if count[p] >= 3]
        if any(e.person in people and e.available(now) == IMPRESSION for e in self.episodes.values()):
            impressions.append(dict(kind='familiar'))
        pending = [m for m in self.matters.values() if m.pending(now) and (m.due(now) or m.evidence.person in people)]
        pending.sort(key=lambda m: (m.evidence.due is None, m.evidence.due, m.seq))
        items = [dict(item=m.evidence.item, due=m.due(now), status=m.status) for m in pending]
        return dict(memories=recent, relevant=display([row[-1] for row in ranked], 3, 4096),
                    matters=display(items, 2, 1024), impressions=display(impressions, 1, 512))

    def sizes(self):
        # Logical bytes of separate records, not a Python heap or a database footprint.
        active = [asdict(r) for r in self.episodes.values()] + [[*key, n] for key, n in self.days.items()]
        active.extend(dict(asdict(m), support=sorted(m.support)) for m in self.matters.values())
        checks = [[key, seq, seq in self.ledger.invalid, list(self.corrections.get(seq, ()))]
                  for key, seq in self.ledger.receipts.items()]
        return dict(active=sum(len(canonical.canonical_bytes(r)) for r in active),
                    history=sum(map(len, self.ledger.history)),
                    receipts=sum(len(canonical.canonical_bytes(r)) for r in checks))


@dataclass(frozen=True)
class Reading:
    receipt: str
    day: int
    value: int


class Meter:
    """Daily outputs survive detail expiry. Corrections cannot query the audit archive."""

    def __init__(self, *, retain_histogram):
        self.ledger = Ledger(dict(id='meter', gen=1))
        self.details = {}
        self.corrections = {}
        self.daily = {}
        self.histograms = {} if retain_histogram else None

    def step(self, events=(), *, drop_details=False):
        new = deepcopy(self)
        for event in events:
            seq = new.ledger.accept(event)
            if seq is None:
                continue
            if isinstance(event, Withdraw):
                day, value = new.corrections.pop(seq)
                new.details.pop(seq, None)
                delta = -value
            else:
                day, value = event.day, event.value
                new.details[seq] = event
                new.corrections[seq] = day, value
                delta = value
            total, peak = new.daily.get(day, (0, None))
            total = reduce_values('sum', [total, delta])
            if new.histograms is not None:
                bins = new.histograms.setdefault(day, Counter())
                bins[value] += -1 if isinstance(event, Withdraw) else 1
                if not bins[value]:
                    del bins[value]
                peak = max(bins, default=None)
            elif isinstance(event, Withdraw):
                if peak == value:
                    peak = None  # No proof of a runner-up, even if the total looks plausible.
            elif day not in new.daily or peak is not None:
                peak = value if peak is None else max(peak, value)
            new.daily[day] = total, peak
        if drop_details:
            new.details.clear()
        return new

    def view(self, day):
        total, peak = self.daily[day]
        return dict(total=total, peak=peak, peak_available=peak is not None)
