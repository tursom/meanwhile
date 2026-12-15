"""Opt-in native speech example. Only the deployment binds a speaker and a listener."""

from dataclasses import dataclass


def say_transform():
    """Declare at story creation, alongside the corresponding speech scope program."""
    return dict(roles={'actor': 'core.Character', 'room': 'core.Scene'}, params={'words': 'core.Text'},
                require=[dict(edge=dict(type='core.LocatedIn', source='actor', target='room'))],
                effects=[], record=dict(type='speech.Spoken'))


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
