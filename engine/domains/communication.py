"""Local conversation actions and the authorized speech observation contract."""

from copy import deepcopy
from dataclasses import dataclass
import json
from pathlib import Path
from typing import Protocol

from compiler import canonical
from . import actions, retained


CONTRACT = 'phenomenal.speech/1'
COMMUNICATE = 'speech.Say'
AFFORDANCES = (actions.HOLD,)
LOCAL_USES = {'rest': ('locomotion',), 'read': ('hands', 'sight'), 'listen': ('sound',)}
FEEDBACK = {**actions.HOLD_FEEDBACK, 'silent': '试着开口，却没发出声音。'}

# The same closed vocabulary is pinned into the Native extension at build time.
FACETS = json.loads(Path(__file__).with_name('communication_facets.json').read_text(encoding='utf-8'))


class PhenomenonArbitrator(Protocol):
    def __call__(self, request: dict) -> list[dict]: ...


def default_actions(*, include_inventory=True):
    """Each host gets its own operation -> trusted handler registry."""
    registry = {COMMUNICATE: actions.Action(_prepare_say, _settle_say)}
    if include_inventory:
        registry[actions.HOLD] = actions.hold
    return registry


def _prepare_say(attempt, graph, bindings):
    from runtime.subjective_patch import check, fields, text

    fields(attempt, ['operation', 'arguments'], ['performance', 'subjective_context'])
    args = attempt['arguments']
    fields(args, ['words'])
    check(len(text(args['words'])) <= 240)
    if 'performance' in attempt:
        fields(attempt['performance'], ['tone'], ['rate'])
        check(attempt['performance']['tone'] in ('casual', 'neutral'))
        check(attempt['performance'].get('rate', 'normal') in ('normal', 'slow', 'fast'))
    if 'subjective_context' in attempt:
        check('performance' in attempt)
        attempt['subjective_context'] = actions.node(attempt['subjective_context'], graph, bindings,
                                                     ('subjective.Thought', 'subjective.Intention'))


def _voice(actor, voice, environment, attempt, graph, arbitrate: PhenomenonArbitrator | None):
    from runtime.subjective_patch import check, fields

    if voice == 'reduced' or 'voice_volume:low' in actor.get('body', {}).get('conditions', ()):
        return {'voice_volume': 'low'}
    effort = attempt.get('performance', {})
    if 'subjective_context' not in attempt:
        rate = effort.get('rate', 'normal')
        return {} if rate == 'normal' else {'speech_rate': rate}
    if arbitrate is None:
        raise ValueError('local phenomenon arbitration required')
    thought = graph['nodes'][attempt['subjective_context']]
    # Scene text is free-form and may include secrets. Only pass known levels.
    scene = {'setting': 'local_conversation'}
    for key, levels in [('lighting', ('dark', 'dim', 'bright')), ('noise', ('quiet', 'normal', 'loud'))]:
        if environment.get(key) in levels:
            scene[key] = environment[key]
    request = dict(scene=scene, words=attempt['arguments']['words'],
                   performance=deepcopy(effort), tension=thought['content'])
    rows = arbitrate(request)
    check(type(rows) is list and len(rows) <= len(FACETS))
    result = {}
    for row in rows:
        fields(row, ['feature', 'channel', 'part', 'interval', 'amplitude'])
        name = row['feature']
        check(type(name) is str and name in FACETS and name not in result)
        channel, part, interval, allowed = FACETS[name]
        check((row['channel'], row['part'], row['interval']) == (channel, part, interval)
              and row['amplitude'] in allowed)
        result[name] = row['amplitude']
    return result


def _settle_say(state, anchor, task, attempt, action_id, command, arbitrate, resolve_item):
    from observation import local_scene, sense_level
    from runtime.subjective_patch import root

    who = task['scope']
    actor = state['characters'][who]
    base = root(who, task['gen'])
    voice = sense_level(state, who, 'speech')
    room = local_scene(actor)
    if not room or 'cognition.Memory' not in actor['capabilities'] or voice == 'blocked':
        command['feedback'][base] = 'silent'
        return None
    graph = anchor.get(base + 'graph')
    features = _voice(actor, voice, state['scenes'][room]['environment'], attempt, graph, arbitrate)
    if features:
        command['facets'][action_id] = features
    return dict(id=action_id, type=COMMUNICATE, params=attempt['arguments'],
                roles=dict(actor='character:' + who, room='scene:' + room))


def project(command, observations):
    """Use the action-time audience, never a later position or a presumed observer."""
    for action, features in command['facets'].items():
        for row in observations[action].values():
            if row['precision'] != 'clear':
                continue
            reached = {k: v for k, v in features.items() if FACETS[k][0] == 'auditory' or row.get('visual_mark')}
            if reached:
                row['facets'] = reached


@dataclass(frozen=True)
class PerceivedFacet:
    scope: str
    generation: int
    minute: int
    causal_seq: int
    local_seq: int
    precision: str
    words: str | None
    appearance: str | None
    facets: tuple[tuple[str, str], ...] = ()

    def __post_init__(self):
        if not all(type(n) is int and 0 <= n <= canonical.MAX_INT
                   for n in (self.generation, self.minute, self.causal_seq, self.local_seq)):
            raise ValueError('invalid speech position')
        if self.precision == 'muffled':
            if self.words is not None:
                raise ValueError('unexpected speech content')
        elif (self.precision not in ('clear', 'self') or type(self.words) is not str
              or not self.words.strip() or len(self.words) > 240):
            raise ValueError('invalid utterance')
        if self.appearance is not None and (self.precision != 'clear' or
                                            not canonical.frame_text_fits(self.appearance, 1440)):
            raise ValueError('invalid appearance')
        for name, amplitude in self.facets:
            if (self.precision != 'clear' or name not in FACETS or amplitude not in FACETS[name][3]
                    or (FACETS[name][0] == 'visual' and not self.appearance)):
                raise ValueError('invalid projected feature')

    def wire(self):
        data = {'type': 'auditory.utterance', 'precision': self.precision}
        if self.words is not None:
            data['words'] = self.words
        if self.appearance is not None:
            data['appearance'] = self.appearance
        if self.facets:
            data['facets'] = dict(self.facets)
        return data


class SpeechPerceptionAdapter:
    @staticmethod
    def sample(deliveries, *, scope, generation, causal_seq, local_seq):
        """Consume speech.observe at the action point, never the end-of-turn scene."""
        row = deliveries.get(scope)
        if row is None:
            return None
        if type(row.get('generation')) is not int or row['generation'] != generation:
            raise PermissionError('stale speech receiver')
        precision = row['precision']
        words = None if precision == 'muffled' else row['words']
        # For self speech visual_mark is the interlocutor, not the speaker.
        mark = row.get('visual_mark') if precision == 'clear' else None
        return PerceivedFacet(scope, generation, row['minute'], causal_seq, local_seq, precision, words, mark,
                              tuple(sorted(row.get('facets', {}).items())))


def facets(view, actor_root, req, appearances):
    from runtime.subjective_patch import check

    # The native /5 journal uses fixed, lossless speech templates. Accept only
    # the witnessed form, never arbitrary event descriptions or expired quotes.
    by_proxy = {proxy: mark for mark, proxy in appearances}
    active = retained.local(view, actor_root)['active']
    for seq in sorted(map(int, active)):
        if seq < req.watermark or seq >= req.causal_seq or not active[str(seq)]['detail']:
            continue
        row = view.get(actor_root + f'observations/rows/{seq:020}')
        check(row and row['subject'] == req.scope and row['seq'] == seq)
        if row['event'] == f'acted_{seq}':
            continue
        check(row['event'] == f'spoken_{seq}')
        precision = row['precision']
        words = mark = None
        if precision in ('clear', 'self'):
            prefix = '听到有人说：“' if precision == 'clear' else '我说过：“'
            check(row['summary'].startswith(prefix) and row['summary'].endswith('”'))
            words = row['summary'][len(prefix):-1]
            if precision == 'clear':
                mark = by_proxy.get(row.get('cues', {}).get('visual/1'))
        yield PerceivedFacet(req.scope, req.generation, row['minute'], seq + 1, seq + 1, precision, words, mark,
                             tuple(sorted(row.get('facets', {}).items())))
