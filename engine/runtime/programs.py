"""Closed, host-bound local graph actions. Never interpret a player's text as IR."""

from compiler import canonical
from .graph import propagation_view, rewrite
from .propagation import propagate
from .reducers import ContributionBatch, record_contributions, reduce_values


def _require(ok):
    if not ok:
        raise ValueError('invalid local graph program or binding')


def programs_cid(programs):
    """An older host must not open protected programs as ordinary frame rules."""
    digest = canonical.digest(programs)
    if any(p.get('op') == 'frame_contribution' for table in programs.values() for p in table.values()):
        return canonical.digest(['frame_contribution/2', digest])
    return digest


def bind_contributions(bp, table):
    """Bind by verified rule, never by the host's name for the program."""
    _require(type(table) is dict and all(type(p) is dict for p in table.values()))
    rules = {r['id']: r for r in bp['rules']}
    policies = {}
    for spec in table.values():
        if spec.get('op') != 'frame_contribution':
            continue
        _require(spec.keys() == {'op', 'rule', 'slot', 'version', 'site', 'max_records', 'max_bytes'}
                 and type(spec['rule']) is str and spec['rule'] in rules
                 and type(spec['version']) is int and spec['version'] > 0
                 and type(spec['site']) is str and spec['site'].strip())
        rule = rules[spec['rule']]
        _require(rule['trigger']['kind'] == 'frame' and spec['slot'] in rule['writes'])
        ContributionBatch({}, max_records=spec['max_records'], max_bytes=spec['max_bytes']).finish()
        _require(policies.setdefault(rule['id'], spec) == spec)
    if not policies:
        return {}
    # No deferred or reconstructed writes into a protected receiver in v1.
    if bp['semantic_tasks']:
        raise ValueError('protected receiver cannot run semantic tasks')
    for rid in policies:
        owned = set(rules[rid]['writes'])
        _require(all(owned.isdisjoint(r['writes']) for key, r in rules.items() if key != rid))
        for p in table.values():
            if p.get('op') in ('rewrite', 'evolution'):
                _require(type(p.get('selector')) is str and p['selector'] not in owned)
            elif p.get('op') == 'aggregate':
                _require(type(p.get('records')) is list)
                for row in p['records']:
                    _require(type(row) is dict and type(row.get('identity')) is dict
                             and type(row['identity'].get('slot')) is str and row['identity']['slot'] not in owned)
            else:
                _require(p.get('op') in ('propagate', 'frame_contribution'))
    return policies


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
