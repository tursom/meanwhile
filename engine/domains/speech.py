"""Local speech in ordinary stories and a separately bound scope-program example."""

from dataclasses import dataclass
import re


def say_transform():
    """Declare at story creation, alongside the corresponding speech scope program."""
    return dict(roles={'actor': 'core.Character', 'room': 'core.Scene'}, params={'words': 'core.Text'},
                require=[dict(edge=dict(type='core.LocatedIn', source='actor', target='room'))],
                effects=[], record=dict(type='speech.Spoken'))


LOCAL = 'speech.LocalSpokenV1'


def enabled(state):
    return state['rewrites']['transforms'].get('speech.Say') == dict(say_transform(), record=dict(type=LOCAL))


def validate(state):
    library = state['rewrites']
    if library['transforms'].get('speech.Say', {}).get('record', {}).get('type') != LOCAL:
        return
    if not enabled(state) or library['projections'].get(LOCAL, {}).get('event'):
        raise ValueError('现场发言变换不匹配或重复登记动作事件投影')
    events = state['graph']['events'] if state['step'] == 0 else state['turn'].get('graph', {}).get('events', {})
    if any(re.fullmatch(r'spoken_[0-9]+', key) for key in events):
        raise ValueError('spoken_数字 是现场发言保留的个人经历标签')


def observe(state, outcome, *, previous=None):
    """One common-language utterance, sampled before the next native action."""
    from domains import recognition
    from observation import local_scene, position, sense_level
    from worldgraph import WorldGraph

    actor = outcome['roles']['actor'].removeprefix('character:')
    words = outcome['params']['words']
    if not words.strip() or len(words) > 240:
        raise ValueError('现场发言需 1 至 240 个字符')
    speaker = state['characters'][actor]
    room = local_scene(speaker)
    voice = sense_level(state, actor, 'speech')
    if not room or 'cognition.Memory' not in speaker['capabilities'] or voice == 'blocked':
        raise ValueError('发言者缺少本地发言能力')
    ref = outcome['roles'].get('addressee')
    target = None
    if ref is not None:
        target = ref.removeprefix('character:')
        if (not ref.startswith('character:') or target == actor or target not in state['characters']
                or position(state['characters'][target]) != room):
            raise ValueError('现场发言的交谈对象必须是同室的另一实例')
    world = WorldGraph._from_validated(state)
    power = {key: int(intensity * (40 if voice == 'reduced' else 100))
             for key, _, intensity, _ in world._search('sound', 'scene:' + room, 2)}
    policy = recognition.policy(state)
    topics = recognition.topics(policy, words)
    deliveries = {}
    for who, person in state['characters'].items():
        here = local_scene(person)
        if not here or 'cognition.Memory' not in person['capabilities']:
            continue
        if who == actor:
            precision = 'self'
        else:
            sound = sense_level(state, who, 'sound')
            level = power.get('scene:' + here, 0)
            if sound == 'blocked' or not level:
                continue
            precision = 'clear' if level >= 50 and sound != 'reduced' else 'muffled'
        deliveries[who] = dict(generation=state['generations']['character:' + who], precision=precision,
                               words=words if precision != 'muffled' else None, minute=outcome['at'])
        people = {}
        if policy:
            people, cues = recognition.visible(state, who, policy.surroundings)
            if topics and precision != 'muffled':
                cues['topic/1'] = topics
            deliveries[who]['context_cues'] = cues
        if precision == 'self':
            # Only the speaker's observations count. Gaze alone is not dialogue.
            feature = people.get(target or speaker.get('gaze'))
            reply = (previous and previous['precision'] == 'clear' and previous.get('visual_mark') == feature)
            if feature and (target or reply):
                deliveries[who]['visual_mark'] = feature
        # A local display label is not evidence that the listener knows the speaker's name.
        if precision == 'clear' and here == room and sense_level(state, who, 'sight') == 'open':
            feature = people.get(actor)
            if feature:
                deliveries[who]['visual_mark'] = feature
            if who == state['controlled_id']:
                if not policy or policy.attribution == 'reader':
                    deliveries[who]['display_speaker'] = actor
                if feature:
                    deliveries[who]['address'] = recognition.address(state, who, feature)
    return deliveries


@dataclass(frozen=True)
class Hearing:
    """One approved direct listener, using the speech fixture's dedicated resolution gauge."""

    speaker: str
    speaker_gen: int
    listener: str
    listener_gen: int
    source: str
    target: str
    route: int
    loudness: str
    words: str
    bandwidth: str
    arbitration: str

    def sample(self, point, kind, receipt):
        if kind != 'action' or receipt['action'] != 'speech.Say':
            return None
        outcome = receipt['outcome']
        if (outcome['type'] != 'speech.Spoken' or outcome['roles']['actor'] != 'character:' + self.speaker
                or outcome['generations']['actor'] != self.speaker_gen
                or point.generation('character:' + self.listener) != self.listener_gen):
            raise ValueError('invalid speech endpoint')
        path = point.sound(self.speaker, self.listener)
        # This domain uses one fixed speaking volume and a two-hop cost budget.
        power = 0 if path is None or path['cost'] > 2 else int(100 * path['intensity'])
        return dict(words=outcome['params']['words'], loudness=power)

    def plan(self, controlled, intent, facts):
        if controlled != self.speaker or not facts:
            raise ValueError('expected controlled speech')
        for action in intent['actions']:
            if (action['type'] not in ('speech.Say', 'spatial.SetDoor', 'spatial.Move')
                    or action['roles']['actor'] != 'character:' + controlled):
                raise ValueError('unbound action or speaker')
        commands = []
        for row in facts:
            event = row['value']
            power = event['loudness']
            # Only the approved frame can carry words. Never send a path or an identity.
            commands.extend([
                dict(op='assign', scope=self.source, fields={self.loudness: power, self.words: event['words']}),
                dict(op='gauge', scope=self.target, metric=self.bandwidth, value=2 if power >= 50 else int(power > 0)),
                dict(op='window', scope=self.target, routes=[self.route], arbitration=self.arbitration),
            ])
        return commands
