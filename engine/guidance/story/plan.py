"""Select teaching from the authorized projection, never from player keywords."""

import re

from .adapter import GuidePlan


def stop(stage):
    return GuidePlan(stage, 'recovery.unknown', 'stop', budget=240)


def _actor(state):
    who = state['controlled_id']
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', who):
        raise ValueError('invalid controlled id')
    return who


def _facet(state, who):
    # Help needs no locations, exits, graph traversal or other actors' pending queues.
    runtime = state.get('evolution') or {}
    active = runtime.get('active')
    if not active:
        return None
    facet = runtime['facets'][active]
    if facet['actor'] != 'character:' + who:
        return None
    layer = runtime['layers'][facet['layer']]
    return dict(space=layer['space'], clock=layer.get('clock'),
                pending=runtime.get('pending', {}).get(active, []))


def domain(facet):
    if facet is None:
        return ()
    if facet['space'] == 'native':
        return ('simulation.facet',)
    if facet['space'] not in ('graph', 'abstract'):
        raise ValueError('unknown space')
    return ('simulation.facet', 'simulation.clock' if facet.get('clock') else 'simulation.instant')


def pending(facet):
    if facet is None:
        return False
    items = facet['pending']
    if not isinstance(items, list) or (items and (not isinstance(items[0]['choices'], list) or not items[0]['choices'])):
        raise ValueError('missing choices')
    return bool(items)


def context_plan(state, *, mode, metadata, flags, regenerate=False):
    if mode not in ('full', 'turn', 'delta') or metadata.get('mode', mode) != mode:
        return stop('context')
    who = _actor(state)
    facet = metadata.get('evolution')
    if facet is None and _facet(state, who) is not None:
        return stop('context')
    limits = ['narration.control']
    if mode == 'delta':
        limits.append('narration.delta')
    if regenerate:
        limits.append('simulation.regenerate')
    base = dict(stage='context', args={'actor_id': who}, variant='tutorial' if mode == 'full' else 'brief',
                budget=450 if mode == 'full' else 120)
    if pending(facet):
        return GuidePlan(**base, topic='simulation.pending', status='needs_input', constraints=tuple(limits),
                         evidence=(('evolution', 'pending', 0),))
    limits.extend(domain(facet))
    if facet and facet['space'] != 'native':
        return GuidePlan(**base, topic='simulation.domain', op='preview', requires=('same_base',),
                         constraints=tuple(limits), evidence=(('evolution',),), more=('turn',))

    if flags - {'director', 'rulesets', 'resources', 'waiting', 'author', 'layered', 'matters',
                'relevant', 'speech', 'recognition'}:
        return stop('context')
    if mode == 'full':
        limits.extend(('narration.material', 'narration.view'))
    limits.append('cognition.memory')
    if 'author' in flags:
        limits.append('authoring.status')
    for flag in ('layered', 'matters', 'relevant', 'speech', 'recognition'):
        if flag in flags:
            limits.append('cognition.' + flag)
    evidence = []
    if 'measurements' in metadata:
        evidence.append(('measurements',))
        limits.append('interaction.compute')
    if 'building' in metadata:
        if metadata['building'].get('protocol') != 'building/1':
            return stop('context')
        evidence.append(('building',))
        limits.append('building.review')
        if 'building.Prepare' in metadata['building'].get('actions', {}):
            limits.append('building.prepare')
    for flag in ('rulesets', 'resources', 'waiting'):
        if flag in flags:
            limits.append('simulation.' + flag)

    more = ('turn', 'locate') if 'building' in metadata else ('turn',)
    if not facet and not regenerate:
        actor = state['characters'][who]
        if (isinstance(actor.get('inventory'), list) and actor['inventory']
                and {'inventory.Carrier', 'spatial.Located'}.issubset(actor['capabilities'])
                and (actor.get('spatial') or {}).get('scene')):
            if mode == 'full':
                limits.append('interaction.transfer')
            more += ('give',)
    if 'director' in flags:
        topic, op = 'simulation.director', 'director'
    elif evidence or flags.intersection({'rulesets', 'waiting'}) or facet or regenerate:
        topic, op = 'onboarding.preview', 'preview'
    elif mode == 'full':
        topic, op = 'onboarding.ordinary', 'commit'
    else:
        topic, op = 'onboarding.ordinary', 'help'
        if 'give' in more:
            topic, more = 'interaction.transfer', ('give', 'turn')
    return GuidePlan(**base, topic=topic, op=op, requires=() if op == 'help' else ('same_base',),
                     more=more, constraints=tuple(limits), evidence=tuple(evidence))


def help_plan(state, topic):
    def help_for(name, op='stop', *, more=(), **kwargs):
        return GuidePlan('help', name, op=op, variant='reference', more=more, **kwargs)

    if state is None and topic == 'topics':
        return help_for('onboarding.generic')
    who = _actor(state)
    facet = _facet(state, who)
    if pending(facet):
        return help_for('simulation.pending', status='needs_input')
    if facet and facet['space'] != 'native':
        return help_for('simulation.domain', 'read', constraints=domain(facet))
    actor = state['characters'][who]
    caps = actor['capabilities']
    located = 'spatial.Located' in caps and bool((actor.get('spatial') or {}).get('scene'))
    carrier = 'inventory.Carrier' in caps and isinstance(actor.get('inventory'), list)
    wallet = 'economy.Wallet' in caps and type(actor.get('cash')) is int
    from domains import speech
    spoken = located and 'perception.Local' in caps and 'rewrites' in state and speech.enabled(state)
    common = [name for name, ok in (('move', located), ('give', located and carrier),
                                     ('pay', wallet), ('speech', spoken)) if ok]
    if located and topic in ('topics', 'turn', 'prepare') and (state.get('resources') or {}).get('building'):
        from building_protocol import binding, guide
        if binding(state) and 'building.Prepare' in guide(state)['actions']:
            common.append('prepare')
    if topic == 'prepare':
        if topic not in common:
            return help_for('interaction.unavailable')
        return help_for('building.prepare', 'read', constraints=('building.review',))
    if topic in ('topics', 'turn'):
        topics = ['turn', *common, 'locate', 'memory', 'author'] if topic == 'topics' else [*common, 'topics']
        return help_for('onboarding.' + topic, 'help', args={'topics': '、'.join(topics)},
                        more=('turn',) if topic == 'topics' else ('topics',),
                        constraints=('cognition.speech',) if spoken and topic == 'turn' else ())
    if topic in ('give', 'move', 'pay'):
        if topic not in common:
            if topic == 'give' and not located:
                return help_for('interaction.give_unlocated')
            return help_for('interaction.unavailable')
        return help_for('interaction.' + topic, 'read' if topic == 'pay' else 'scene', args={'actor_id': who},
                        more=('locate',) if topic == 'give' else ('turn',))
    if topic == 'speech':
        return help_for('cognition.speech', 'scene') if spoken else help_for('interaction.unavailable')
    if topic == 'memory':
        return help_for('cognition.memory', 'scene')
    if topic == 'locate':
        return help_for('building.locate', 'locate')
    if topic in ('author', 'author-apply'):
        return help_for('authoring.confirm' if topic == 'author' else 'authoring.apply',
                        status='needs_input', requires=('confirmed', 'same_base'))
    return help_for('recovery.topic', 'help', status='stop', more=('topics',))


def query_plan(command):
    topic = 'narration.scene' if command == 'scene' else 'narration.query'
    return GuidePlan('query', topic)
