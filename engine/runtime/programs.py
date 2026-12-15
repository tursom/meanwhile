"""Closed, host-bound local graph actions. Never interpret a player's text as IR."""

from compiler import canonical
from .graph import propagation_view, rewrite
from .propagation import propagate
from .reducers import record_contributions, reduce_values


def _require(ok):
    if not ok:
        raise ValueError('invalid local graph program or binding')


def _graph(local, program, scope):
    slot = program.get('selector')
    _require(type(slot) is str and slot in local['selections'])
    graph = local['selections'][slot].get('graph')
    _require(type(graph) is dict and graph.get('scope') == scope)
    return graph


def recall(local, scope, program, seeds):
    _require(program.keys() == {'op', 'selector', 'spec', 'limits'} and program['op'] == 'propagate')
    graph = _graph(local, program, scope)
    limits = dict(program['limits'])
    limits['counters'] = {k: local['metrics']['current'][k] for k in limits.get('counters', {})}
    authorized = propagation_view(graph, scope=scope, limits=limits,
                                  scale=program['spec']['transfer']['scale'])
    result = propagate(authorized, seeds, program['spec'])
    _require(result['complete'])
    return result


def execute(local, scope, name, program):
    if program.get('op') == 'evolution':
        from .evolution import execute
        return execute(local, scope, program)
    if program.get('op') == 'rewrite':
        _require(program.keys() == {'op', 'selector', 'operations', 'limits'})
        graph = _graph(local, program, scope)
        result = rewrite(graph, program['operations'], scope=scope, limits=program['limits'])
        local['selections'][program['selector']] = {'graph': result}
        return {'changed': result != graph}
    _require(program.keys() == {'op', 'records', 'reducer', 'options', 'max_records', 'max_bytes'}
             and program['op'] == 'aggregate')
    ledger = local.setdefault('ledgers', {}).setdefault(name, {})
    records = program['records']
    for row in records:
        _require(row['identity']['scope'] == scope)
    result = record_contributions(ledger, records, max_records=program['max_records'],
                                  max_bytes=program['max_bytes'])
    value = reduce_values(program['reducer'], list(result['state'].values()), **program['options'])
    local['ledgers'][name] = result['state']
    local.setdefault('aggregates', {})[name] = value
    canonical.canonical_bytes(local)
    return dict(value=value, added=len(result['accepted']))
