"""Host topology for the locked evolution domain. No grants come from story input."""

from functools import lru_cache
from types import SimpleNamespace

from .checker import Bindings
from .lowering import prepare


# Delayed channels have distinct emission ports. Even reciprocal bridges have
# no instantaneous cycle: only a later action may write another emission port.
@lru_cache(maxsize=32)
def topology(axes, channels):
    """axes: clock/clockless-layer keys; channels: (bridge, source facet, axis, target facet)."""
    version = '1.0.0'
    assembly = dict(api_version='story.assembly/1', story=dict(id='evolution', version=version),
                    imports=[dict(package='evolution', version=version)], world_scopes=[], entities=[], wiring=[])
    limits = dict(max_depth=1, max_nodes=1, max_bytes=128)
    package = dict(api_version='package.manifest/1', package=dict(id='evolution', version=version),
                   types=[dict(id='Emitter', kind='Node'), dict(id='Mounted', kind='Edge')],
                   channels=[dict(id='signal')],
                   slots=[dict(id='code', kind='Integer', min=0, max=127), dict(id='local', kind='Selector')],
                   metrics=[dict(id='ticks', type='Counter', initial=0),
                            dict(id='capacity', type='Gauge', min=0, max=1, initial=1)],
                   projections=[dict(id='pulse', direction='inbound', anonymize_unidentified=True,
                                     limits=dict(max_hops=1, max_visited_nodes=1, max_bytes=128),
                                     lod_levels=[dict(name='signal', cost=1, fields=['code'])])],
                   arbitrations=[dict(id='receive', capacity_metric='capacity', mode='multi_slot_preempt',
                                      preempt_threshold=1, score_expr='1')], presets={})
    names = {axis: f'axis{i}' for i, axis in enumerate(axes)}
    grants, senders = {}, {}
    for axis, name in names.items():
        package['presets'][name] = dict(scope_kind='evolution', attach_metrics=['ticks', 'capacity'],
                                       attach_arbitrations=['receive'], capability_requests=[])
        assembly['entities'].append(dict(id=name, preset=f'evolution.{name}'))
    for i, (_, sender, axis, _) in enumerate(channels):
        source = senders.setdefault(sender, f'port{len(senders)}')
        name = names[axis]
        slot = f'signal{i}'
        package['presets'][name]['capability_requests'].append(dict(slot=slot, action='INGEST', projection='pulse'))
        endpoint = f'{name}.{slot}'
        wire = dict(from_scope=source, to_entity_slots=[endpoint], channel='evolution.signal',
                    out_policy='evolution.pulse', valid_while_edge='evolution.Mounted',
                    constraints=dict(limits, allow_cycle=False))
        assembly['wiring'].append(wire)
        grants[source, endpoint, wire['channel'], wire['out_policy'], wire['valid_while_edge']] = (
            dict(id=f'out{i}', holder=source, action='PROJECT_OUT', revision=1),
            dict(id=f'in{i}', holder=name, action='INGEST', revision=1))
    assembly['world_scopes'] = [dict(id=name, kind='evolution.Emitter') for name in senders.values()]
    generations = dict.fromkeys([*senders.values(), *names.values()], 1)
    candidate = prepare(assembly, [package], bindings=Bindings(generations, grants))
    ir = candidate.ir
    trust = SimpleNamespace(lockfile=ir['lockfile'], scopes=ir['meta_topology']['scopes'], contracts={},
                            grants={g['id']: ir['artifact_digest'] for pair in grants.values() for g in pair},
                            limits=dict(limits, max_hops=1, max_visited_nodes=1))
    return ir, trust, {axis: candidate.report['instances'][name] for axis, name in names.items()}
