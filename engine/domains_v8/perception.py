"""Trusted world adapter. Only permitted feature codes enter arbitration."""

from copy import deepcopy

from compiler_v8.expressions import evaluate
from runtime_v8 import metrics, projection

from .cognition import RULES, require


def _physical(events, gains, slots):
    senses = RULES['senses']
    signals = senses['signals']
    for event in events:
        if not event.get('reachable', True):
            continue
        signal = signals[event['signal']]
        channel = signal['channel']
        gain = gains.get(channel, 0)
        require(type(gain) is int and 0 <= gain <= 100)
        if not gain:
            continue
        if channel == 'audio':
            strength = loudness(event['loudness'], gain)
            if strength <= senses['noise_floor']:
                continue
            if strength < senses['near_threshold'] and 'far' in signal:
                signal = signals[signal['far']]
        frame = {'signal': signal['code'], 'salience': signal.get('salience', event['salience']),
                 'sensory_surprise': signal.get('surprise', event['surprise']),
                 'detail': event.get(signal['detail'], 0) if 'detail' in signal else 0}
        yield {slots[k]: v for k, v in frame.items()}


def loudness(value, gain):
    require(all(type(n) is int and 0 <= n <= 100 for n in (value, gain)))
    return value * gain // 100


def sample(bp, binding, route, source_projection, state, events, gains, held):
    """One sampling window, one live route. Gain is linear percent, not dB."""
    slots = binding['slots']
    plan = deepcopy(source_projection)
    for local, remote in [('max_visited_nodes', 'max_nodes'), ('max_bytes', 'max_bytes')]:
        plan['limits'][local] = min(plan['limits'][local], route['limits'][remote])
    candidates = [(plan, frame, {}) for frame in _physical(events, gains, slots)]
    values = metrics.values(bp, state, {})
    arb, = bp['arbitrations']
    result = projection.window(bp, arb['id'], values, held, candidates)
    accepted = ([result['focus']] if result['focus'] else []) + result['samples']
    signals = {s['code']: s for s in RULES['senses']['signals'].values()}
    trigger = dict(kind='frame', projection=binding['projections']['human_sensory_in'])
    tasks = []
    for report in accepted:
        fields = report.pop('fields')
        signal = signals[fields[slots['signal']]]
        features = report['features'] = signal['features'].copy()
        if 'detail' in signal and fields.get(slots['detail']):
            features[signal['detail']] = fields[slots['detail']]
        for rule in bp['rules']:
            if rule['trigger'] == trigger and evaluate(rule['guard_ast'], fields | values):
                tasks.extend(e['task'] for e in rule['effects'] if 'task' in e)
    result['tasks'] = list(dict.fromkeys(tasks))
    return result
