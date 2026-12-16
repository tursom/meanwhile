"""Subject-local evidence from successful built-in action effects."""

import re

from domains import recognition
from observation import local_scene


def enabled(state):
    policy = recognition.policy(state)
    return set(policy.actions) if policy else set()


def validate(state):
    actions = enabled(state)
    if not actions:
        return
    for kind in actions:
        if state['rewrites']['projections'].get(kind, {}).get('event'):
            raise ValueError(f'{kind} 已自动登记经历，不能重复配置事件投影')
    events = state['graph']['events'] if state['step'] == 0 else state['turn'].get('graph', {}).get('events', {})
    if any(re.fullmatch(r'acted_[0-9]+', key) for key in events):
        raise ValueError('acted_数字 是动作经历保留标签')


def check_sources(plan):
    links = getattr(plan.request.graph, 'event_sources', {})
    if len(set(links.values())) != len(links):
        raise ValueError('同一动作不能绑定多个客观事件')
    for key, action in links.items():
        event = plan.request.graph.events.get(key)
        if not event or key in plan.state['graph']['events'] or not plan.observations.get(action):
            raise ValueError('事件来源需要本轮新事件和已生效的自动记录动作')
        if event.participants or event.witnesses:
            raise ValueError('已关联动作的客观事件不能重复登记或扩大经历受众')


def observe(state, outcome):
    policy = recognition.policy(state)
    kind = outcome['type']
    if kind not in policy.actions:
        raise ValueError('未启用的动作经历来源')
    roles = outcome['roles']
    for role, ref in roles.items():
        if state['generations'].get(ref) != outcome['generations'][role]:
            raise ValueError('动作经历来源代次已变化')
    effects = {(e['owner'], e['field']): e for e in outcome['effects']}
    audience = {}

    def deliver(role, summary, *, other=None, item=None):
        who = roles[role].removeprefix('character:')
        person = state['characters'][who]
        if not local_scene(person) or 'cognition.Memory' not in person['capabilities']:
            return
        people, cues = recognition.visible(state, who, policy.surroundings)
        if item:
            label, mark = recognition.handled_item(state, who, item)
            summary += label
            if mark and policy.surroundings:
                cues['item/1'] = sorted({*cues.get('item/1', ()), mark})
        record = dict(generation=outcome['generations'][role], minute=outcome['at'],
                      source=kind, summary=summary + '。', context_cues=cues)
        if other and (feature := people.get(roles[other].removeprefix('character:'))):
            record['visual_mark'] = feature
        audience[who] = record

    if kind == 'inventory.Give':
        item = roles['item'].removeprefix('item:')
        for role, giving in [('actor', True), ('recipient', False)]:
            effect = effects.get((roles[role], 'inventory'))
            if not effect or (item in effect['before']) != giving or (item in effect['after']) == giving:
                raise ValueError('交付回执缺少实际归属变化')
        deliver('actor', '我交出了', other='recipient', item=item)
        deliver('recipient', '我收到了', other='actor', item=item)
    elif kind == 'spatial.SetDoor':
        effect = effects.get(('passage:' + outcome['params']['passage'], 'door'))
        if effect and effect['before'] != effect['after']:
            verb = {'open': '打开', 'locked': '锁上', 'closed': '解锁' if effect['before'] == 'locked' else '关上'}
            deliver('actor', f"我{verb[effect['after']]}了门")
    return audience
