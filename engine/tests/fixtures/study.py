"""Study rules used by the letter scene; not a default engine domain."""

from observation import local_scene, sense_level
import scenes
from runtime.activities import lifecycle_signals
from runtime.subjective_patch import check, fields


class StudyDomain:
    def configure(self, state, room, passage, ledger, letter=None, events=()):
        edge = state['passages'][passage]
        check(room in (edge['a'], edge['b']) and ledger != letter)
        outside = edge['b'] if edge['a'] == room else edge['a']
        for item in (ledger, letter):
            if item is not None:
                check(scenes.item_rooms(state).get(item) == room and item not in scenes.owners(state))
        for event in events:
            fields(event, ['at', 'kind', 'actor'])
            check(event['kind'] in ('footsteps', 'enter') and event['actor'] in state['characters']
                  and event['actor'] != state['controlled_id'])
        return dict(room=room, outside=outside, passage=passage, ledger=ledger, letter=letter), list(events), {}

    def schema(self, config):
        claims = dict(search=[dict(key='character:$actor/hands', capability='anatomy.Hands', mode='exclusive'),
                              dict(key='scene:' + config['room'] + '/desk', mode='exclusive'),
                              dict(key='item:' + config['ledger'], mode='exclusive')],
                      walk=[dict(key='character:$actor/locomotion', capability='spatial.Located', mode='exclusive')])
        signals = lifecycle_signals()
        for code in ('auditory.footsteps', 'auditory.door', 'auditory.rustle'):
            signals[code] = dict(channel='sound', levels=['low', 'high'])
        for code in ('visual.open_drawer', 'visual.letter'):
            signals[code] = dict(channel='sight', levels=[])
        signals['activity.obtained_ledger'] = dict(channel='self', levels=[])
        return dict(id='study/1', claims=claims, signals=signals)

    def validate(self, args):
        fields(args, ['kind', 'approach', 'time_budget'], ['intention_ref'])
        check(args['kind'] in ('search', 'walk') and args['approach'] in ('careful', 'hasty'))
        check(args['time_budget'] <= 60)

    def describe(self, plan, status):
        return f"{plan['kind']}:{status}:{plan['approach']}"

    def plan(self, frame, who, args):
        cfg, state = frame.config, frame.state
        person = state['characters'][who]
        if args['kind'] == 'search':
            allowed = (local_scene(person) == cfg['room'] and
                       {'anatomy.Hands', 'inventory.Carrier'} <= set(person['capabilities']) and
                       not any(person['hands'].values()))
            stages = [('drawer', 2), ('shelf', 6), ('finish', 10)]
        else:
            allowed = (local_scene(person) == cfg['outside'] and state['passages'][cfg['passage']]['door'] == 'open'
                       and sense_level(state, who, 'mobility') != 'blocked')
            stages = [('arrive', 4)]
        if allowed:
            high = args['approach'] == 'hasty'
            checkpoints = [dict(stage=name, at=frame.at + (delay // 2 if high else delay)) for name, delay in stages]
            return dict(checkpoints=checkpoints, amplitude='high' if high else 'low')

    def adjust(self, frame, activity, change):
        fields(change, ['approach'])
        plan = activity['plan']
        check(activity['kind'] == 'search' and change['approach'] == 'hasty' and plan['amplitude'] == 'low')
        for cp in plan['checkpoints']:
            cp['at'] = frame.at + (cp['at'] - frame.at + 1) // 2
        plan['amplitude'] = 'high'
        if activity['completed_checkpoints']:
            frame.emit('auditory.rustle', frame.config['room'], amplitude='high')
        return change

    def external(self, frame, event):
        cfg, state = frame.config, frame.state
        room, outside, passage = cfg['room'], cfg['outside'], cfg['passage']
        visitor = event['actor']
        check(local_scene(state['characters'][visitor]) == outside)
        if event['kind'] == 'footsteps':
            frame.emit('auditory.footsteps', outside, amplitude='high')
            return
        if state['passages'][passage]['door'] == 'closed':
            frame.action('spatial.SetDoor', visitor, dict(passage=passage, door='open'))
        frame.action('spatial.Move', visitor, dict(route=[room]))
        frame.emit('auditory.door', room, amplitude='high')
        for a in frame.book['entities'].values():
            if a['status'] == 'active' and a['kind'] == 'search':
                frame.finish(a, 'interrupted')
        if 'search_drawer' in state['scenes'][room]['details']:
            frame.emit('visual.open_drawer', room, recipient=visitor)

    def checkpoint(self, frame, activity, stage):
        cfg, state = frame.config, frame.state
        room, who = cfg['room'], activity['actor']
        if stage == 'arrive':
            frame.action('spatial.Move', who, dict(route=[room]))
            return
        if stage in ('drawer', 'shelf'):
            frame.emit('auditory.rustle', room, amplitude=activity['plan']['amplitude'])
        if stage == 'drawer':
            frame.changes['scenes'] = {room: dict(details=dict(search_drawer='书桌抽屉敞开，桌面文件被翻乱。'))}
            letter = cfg['letter']
            if (letter and letter not in scenes.owners(state) and scenes.item_rooms(state).get(letter) == room
                    and sense_level(state, who, 'sight') == 'open' and frame.at < activity['plan']['deadline']):
                frame.emit('visual.letter', room, recipient=who)
                frame.pause(activity, 'dynamic_discovery')
        if stage == 'shelf':
            item = cfg['ledger']
            if item not in scenes.owners(state) and scenes.item_rooms(state).get(item) == room:
                frame.action('inventory.PickUp', who, {}, item='item:' + item)
                frame.emit('activity.obtained_ledger', who)
