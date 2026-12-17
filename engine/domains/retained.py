"""The /5 trial's projection of authorized accounts, topic stubs and day counts."""

import json

from compiler.candidates import CandidatePlan
from . import experience
from trial_receipts import Recorder


FORMAT = 'meanwhile.scopes/5'
MATTERS_FORMAT = 'meanwhile.scopes/6'
FORMATS = (FORMAT, MATTERS_FORMAT)
POLICY = '@scope/retention/1'
LEGACY = 'v1_legacy_retained'
SCOPED = 'v2_scoped_fidelity'


def cognition_policy(graph):
    version = LEGACY if graph is None else graph.get('cognition_policy', LEGACY)
    if version not in (LEGACY, SCOPED):
        raise ValueError('unsupported cognition policy')
    return version


def permits(version, tier, *, direct=False):
    if version == SCOPED:
        return tier == 'vivid' or (direct and tier == 'gist')
    if version == LEGACY:
        return tier in ('vivid', 'gist')
    raise ValueError('unsupported cognition policy')


def policy():
    # Intersection with topics actually granted by the pinned story at delivery.
    return dict(experience._POLICY, vivid=experience._VIVID, details=128, gists=256,
                topics=['房租', '行李箱', '北极熊', '甜品', '留学'])


def check_policy(private):
    if private.get(POLICY) != policy():
        raise ValueError('分层试用策略与当前引擎不符')


class MatterWitnesses(Recorder):
    """Only the marked item's identity at dispatch, never a late lookup by label."""

    def __init__(self, evidence):
        super().__init__('matter-witnesses/1')
        self.requests = {}
        self.items = {}
        if not isinstance(evidence, list) or not 1 <= len(evidence) <= 64:
            raise ValueError('事项证据数量无效')
        for link in evidence:
            if not isinstance(link, dict) or not isinstance(link.get('change'), dict):
                raise ValueError('事项证据无效')
            change = link['change']
            if change.get('op') == 'confirm':
                if not isinstance(link.get('action'), str) or not isinstance(change.get('item'), str):
                    raise ValueError('事项标的无效')
                self.requests.setdefault(link['action'], set()).add(change['item'])

    def capture(self, state, kind, key, at, value):
        if kind != 'action':
            return
        for item in self.requests.get(key, ()):
            if item not in state['items']:
                raise ValueError('确认时标的物品不存在')
            self.items.setdefault(key, {})[item] = dict(name=state['items'][item]['name'],
                                                       generation=state['generations']['item:' + item], at=at)


def local(view, root, *, minute=None):
    now = view.now if minute is None else minute
    cache = getattr(view, '_retained_query', None)
    if cache is not None and (root, now) in cache:
        return cache[root, now]
    check_policy(view)
    data = view.get(root + 'retained/1')
    if data is None:
        if view.get(root + 'observations/next'):
            raise ValueError('缺少本人保留状态')
        data = dict(active={}, days={}, next_loss=None)
    if data['next_loss'] is not None and now >= data['next_loss']:
        data = experience._native('retained_projection', local=data, policy=policy(),
                                  turn=view.hot['tracking']['turn'], minute=now)
    if cache is not None:
        cache[root, now] = data
    return data


def stub(who, seq, slot):
    """A topic-only account needs no original quote. Older slots lack these fields."""
    if slot['detail'] or 'precision' not in slot:
        return None
    if slot['precision'] not in ('self', 'clear') or not slot['topics']:
        raise ValueError('无效梗概')
    cues = {} if slot['visual'] is None else {'visual/1': slot['visual']}
    return dict(slot, seq=seq, subject=who, event=f'spoken_{seq}', cues=cues, epistemic_source='perceived',
                role='core.Participated' if slot['precision'] == 'self' else 'core.Witnessed')


def available(row, active, *, automatic, turn, minute):
    """Apply the irreversible ceiling before projection, cue matching or rehearsal."""
    if active is None:
        return row
    slot = active.get(str(row['seq'])) if automatic else None
    if automatic and slot is None:
        return None
    strength = experience._retention(row, turn, minute)
    if strength >= experience._VIVID and (not automatic or slot['detail']):
        return row
    if strength < experience._GIST or not slot or not slot['topics']:
        return None
    topics = slot['topics']
    prefix = '我提过' if row['precision'] == 'self' else '听人提过'
    cues = {'topic/1': list(topics.values())}
    if 'visual/1' in row['cues']:
        cues['visual/1'] = row['cues']['visual/1']
    return dict(row, summary=prefix + '、'.join(sorted(topics)) + '。', cues=cues, precision='gist')


def project(row, *, layered, turn, minute):
    item = experience.project(row, turn=turn, minute=minute)
    if item and layered:
        fidelity = {'self': 'verbatim', 'clear': 'verbatim', 'gist': 'gist'}
        item.update(fidelity=fidelity.get(row.get('precision'), 'account'), source=row['epistemic_source'])
    return item


def impressions(view, root, visible):
    days = local(view, root)['days']
    proxies = view.get(root + 'recognition/visual/1') or {}
    today = view.now // 1440
    first = max(0, today // 30 - 35) * 30
    matches = []
    for feature in sorted(visible):
        if feature in proxies:
            dates = days.get(str(proxies[feature]), {})
            if sum(first <= int(day) <= today for day in dates) >= 3:
                matches.append(dict(kind='heard_often', feature=feature, summary='多次听过有这种特征的人说话。'))
    rows = matches[:1]
    if len(json.dumps(rows, ensure_ascii=False, separators=(',', ':')).encode()) > 512:
        rows = []
    return dict(rows=rows, complete=True, truncated=len(matches) > len(rows))


def matter_status(entry, minute):
    if (entry['status'] in ('open', 'disputed') and entry['expires'] is not None
            and minute >= entry['expires']):
        return 'expired'
    return entry['status']


def _pending(view, root, visible):
    """Complete local selector. No client-visible truncation or mutation here."""
    book = view.get(root + 'matters/1') or {}
    proxies = view.get(root + 'recognition/visual/1') or {}
    present = {proxies[feature]: feature for feature in visible if feature in proxies}
    pending = []
    for entry in book.values():
        if matter_status(entry, view.now) not in ('open', 'disputed'):
            continue
        deadline = entry['due']
        due = deadline is not None and view.now >= deadline
        if not due and entry['proxy'] not in present:
            continue
        pending.append(((not due, deadline is None, deadline, entry['seq']), entry))
    return [(not order[0], entry, present.get(entry['proxy'])) for order, entry in sorted(pending)]


MATTER_CHOICES = CandidatePlan(
    max_frames=256,
    slots=[dict(id='item', kind='FrameText', max_utf8_bytes=192),
           dict(id='feature', kind='FrameText', max_utf8_bytes=1440),
           dict(id='outgoing', kind='Boolean'), dict(id='held', kind='Boolean'),
           dict(id='disputed', kind='Boolean'), dict(id='due', kind='Integer', min=0, max=1)],
    rules=[dict(kind='consider_delivery', when='outgoing and held and not disputed', score='due', priority=1,
                emit=['item', 'feature'], basis=['held', 'due']),
           dict(kind='consider_clarification', when='disputed', score='due', priority=2,
                emit=['item', 'feature'], basis=['disputed', 'due'])])


def matter_frames(view, root, visible, state, who):
    """Resolve private bindings here. The plan never receives a world or matter ID."""
    result = []
    for due, entry, feature in _pending(view, root, visible.values()):
        if not feature:
            continue
        outgoing = entry['direction'] == 'give'
        peer, generation = entry['recipient' if outgoing else 'giver']
        item, item_gen = entry['item']
        if (state['generations'].get(peer) != generation or state['generations'].get(item) != item_gen
                or visible.get(peer.removeprefix('character:')) != feature):
            continue
        held = item.removeprefix('item:') in state['characters'][who].get('inventory', ())
        result.append(dict(item=entry['label'], feature=feature, outgoing=outgoing, held=held,
                           disputed=entry['status'] == 'disputed', due=int(due)))
    return result


def matters(view, root, visible):
    """Only the local reminder is public. Never expose the host's binding keys."""
    pending = _pending(view, root, visible)
    rows = []
    for due, entry, feature in pending[:2]:
        item = dict(item=entry['label'], status=entry['status'], due=due)
        if entry['status'] == 'open':
            item.update(direction=entry['direction'], due_minute=entry['due'])
            if feature:
                item['feature'] = feature
        else:
            item['summary'] = '需要核对。'
        if len(json.dumps([*rows, item], ensure_ascii=False, separators=(',', ':')).encode()) > 1024:
            break
        rows.append(item)
    return dict(rows=rows, complete=True, truncated=len(rows) < len(pending))
