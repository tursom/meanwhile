"""A darkroom with one developing tank and a shared workbench."""

from observation import local_scene
from runtime.activities import lifecycle_signals
from runtime.subjective_patch import check, fields


class Darkroom:
    def configure(self, state, *, room='street', developer=1, red_light=True, events=()):
        check(room in state['scenes'] and type(developer) is int and developer >= 0)
        check(type(red_light) is bool)
        events = list(events)
        for event in events:
            fields(event, ['kind', 'at'])
            check(event['kind'] == 'light_leak')
        return dict(room=room, red_light=red_light), events, dict(developer=developer)

    def schema(self, config):
        hands = dict(key='character:$actor/hands', capability='anatomy.Hands', mode='exclusive')
        bench = dict(key='scene:' + config['room'] + '/bench', mode='shared')
        tank = dict(key='scene:' + config['room'] + '/tank', mode='exclusive')
        claims = dict(develop=[hands, bench, tank], dry=[hands, bench])
        signals = lifecycle_signals()
        for code in ('visual.red_light', 'visual.negative', 'visual.light_leak'):
            signals[code] = dict(channel='sight', levels=[])
        signals['olfactory.developer'] = dict(channel='smell', levels=[])
        signals['activity.overexposed'] = dict(channel='self', levels=[])
        return dict(id='darkroom/1', claims=claims, signals=signals)

    def validate(self, args):
        fields(args, ['kind', 'amplitude', 'time_budget'], ['intention_ref'])
        check(args['kind'] in ('develop', 'dry') and args['amplitude'] in ('low', 'high'))
        check(10 <= args['time_budget'] <= 60)

    def describe(self, plan, status):
        return f"{plan['kind']}:{status}:{plan['amplitude']}"

    def plan(self, frame, who, args):
        person = frame.state['characters'][who]
        if (local_scene(person) != frame.config['room'] or 'anatomy.Hands' not in person['capabilities']
                or any(person['hands'].values())):
            return None
        if args['kind'] == 'develop':
            if not frame.book['resources']['developer']:
                return None
            stop = 6 if args['amplitude'] == 'high' else 8
            stages = [('immerse', 2), ('stop', stop), ('fix', stop + 2)]
        else:
            stages = [('hang', 2), ('dry', 5)]
        return dict(checkpoints=[dict(stage=stage, at=frame.at + delay) for stage, delay in stages])

    def adjust(self, frame, activity, change):
        fields(change, ['amplitude'])
        plan = activity['plan']
        check(activity['kind'] == 'develop' and change['amplitude'] == 'high')
        check(activity['completed_checkpoints'] and plan['checkpoints'][0]['stage'] == 'stop')
        check(plan['checkpoints'][0]['at'] == activity['started_at'] + 8)
        check(plan['checkpoints'][0]['at'] - 2 > frame.at)
        for cp in plan['checkpoints']:
            cp['at'] -= 2
        return change

    def external(self, frame, event):
        check(event['kind'] == 'light_leak')
        for activity in frame.book['entities'].values():
            if activity['kind'] == 'develop' and activity['status'] == 'active':
                frame.emit('visual.light_leak', frame.config['room'])
                frame.finish(activity, 'interrupted')

    def checkpoint(self, frame, activity, stage):
        room = frame.config['room']
        if stage == 'immerse':
            resources = frame.book['resources']
            check(resources['developer'] > 0)
            resources['developer'] -= 1
            if frame.config['red_light']:
                frame.emit('visual.red_light', room)
            frame.emit('olfactory.developer', room)
        elif stage == 'stop':
            # The bath has its own exposure limit, independent of the actor's budget.
            immersed = activity['completed_checkpoints'][0]['at']
            if frame.at - immersed > 4:
                frame.emit('activity.overexposed', activity['actor'])
                frame.finish(activity, 'failed')
        elif stage == 'fix' and not frame.config['red_light']:
            frame.emit('visual.negative', room)
