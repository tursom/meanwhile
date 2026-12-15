"""Optional trusted host adapter for Runtime(..., programs=...). Not author IR.

Both the fixed operations and policies must come from the host. Never accept
these inputs from a command, assembly, task reply, or persisted player data.
Rebind on policy, artifact, generation or seed changes. The caller owns live
authority and must install the result only alongside the checked artifact.
"""

import re

from . import canonical, errors as err, verify
from .checker import require


def compile_graph_programs(ir, trust_context, *, declarations, initial, policies):
    """Check {scope: {name: {selector, operations}}} against the exact Runtime seed.

    policies[(artifact_digest, scope_id, generation, local_selector)] is a
    trusted graph.rewrite limits record with an explicit operation allowlist.
    The returned detached programs contain no graph data or dynamic arguments.
    """
    from runtime_v8.graph import rewrite

    doc = verify(ir, trust_context)
    scopes = {s['id']: s for s in doc['meta_topology']['scopes']}
    declarations = canonical.loads(canonical.canonical_bytes(declarations))
    initial = canonical.loads(canonical.canonical_bytes(initial))
    require(type(declarations) is dict and type(initial) is dict, '/programs', 'expected host tables')
    programs = {}
    for sid, table in declarations.items():
        p = err.child('/programs', sid)
        require(sid in scopes, p, 'unbound scope', err.E_CAPABILITY_UNGRANTED)
        require(type(table) is dict, p, 'expected program table')
        scope = scopes[sid]
        ref = dict(id=sid, gen=scope['gen'])
        bp = doc['scope_blueprints'][scope['blueprint']]
        selectors = {s['id'] for s in bp['slots'] if s['kind'] == 'Selector'}
        programs[sid] = {}
        for name, spec in table.items():
            path = err.child(p, name)
            require(re.fullmatch('[A-Za-z][A-Za-z0-9_]{0,63}', name) and type(spec) is dict and
                    spec.keys() == {'selector', 'operations'}, path, 'expected fixed rewrite declaration')
            slot, operations = spec['selector'], spec['operations']
            require(type(slot) is str and slot in selectors, path + '/selector', 'unknown local Selector',
                    err.E_UNRESOLVED_SYMBOL)
            key = doc['artifact_digest'], sid, ref['gen'], slot
            limits = canonical.loads(canonical.canonical_bytes(policies.get(key)))
            require(type(limits) is dict and type(limits.get('allowed_ops')) is list and
                    {'type_version', 'max_steps', 'max_nodes', 'max_bytes', 'max_operations'} <= limits.keys(),
                    path, 'missing closed host policy', err.E_CAPABILITY_UNGRANTED)
            if 'max_edges' in trust_context.limits:
                limits.setdefault('max_edges', trust_context.limits['max_edges'])
            for field, n in limits.items():
                if field.startswith('max_'):
                    cap = trust_context.limits.get(field, canonical.MAX_INT)
                    require(type(n) is type(cap) is int and 0 < n <= cap, path + '/limits/' + field,
                            'graph limit exceeded', err.E_BUDGET_EXCEEDED)
            require(type(operations) is list and 0 < len(operations) <= limits['max_operations'],
                    path + '/operations', 'expected bounded operation list', err.E_BUDGET_EXCEEDED)
            for i, op in enumerate(operations):
                require(type(op) is dict and op.get('op') in limits['allowed_ops'], f'{path}/operations/{i}',
                        'operation not granted', err.E_CAPABILITY_UNGRANTED)
            try:
                seed = initial[sid]['selections'][slot]
                require(type(seed) is dict and seed.keys() == {'graph'}, path + '/selector',
                        'expected graph-only selection')
                rewrite(seed['graph'], operations, scope=ref, limits=limits)
            except err.VerifierError:
                raise
            except (KeyError, ValueError, TypeError, IndexError, ArithmeticError):
                require(False, path, 'invalid seed or rewrite', err.E_INVALID_TRANSFORM_MODE)
            programs[sid][name] = dict(op='rewrite', selector=slot, operations=operations, limits=limits)
    canonical.canonical_bytes(programs)
    return programs
