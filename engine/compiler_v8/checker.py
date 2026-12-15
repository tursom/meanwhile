"""Checks before lowering. This module consumes grants, it never issues them."""

from dataclasses import dataclass
from typing import Mapping

from . import errors as err
from .resolver import lookup


def require(ok, path, message, code=err.E_INVALID_SCHEMA):
    if not ok:
        raise err.VerifierError(err.Diagnostic('check', path, code, message))


@dataclass(frozen=True)
class Bindings:
    # The assembly host supplies *current* generations and active, paired permissions.
    generations: Mapping[str, int]
    grants: Mapping[tuple[str, str, str, str, str], tuple[dict, dict]]
    levels: frozenset[str] = frozenset()
    # Optional early rejection only. Execution still requires an independent TrustContext.
    limits: Mapping[str, int] | None = None


def check_route(resolver, wire, endpoint, bindings, worlds, requests, path):
    source = wire['from_scope']
    channel, policy, edge = (wire[k] for k in ('channel', 'out_policy', 'valid_while_edge'))
    resolver.resolve(channel, 'channels', path + '/channel')
    _, _, condition = resolver.resolve(edge, 'types', path + '/valid_while_edge')
    resolver.resolve(policy, 'projections', path + '/out_policy')
    require(source in worlds and condition['kind'] == 'Edge' and not wire['constraints']['allow_cycle'],
            path, 'expected an acyclic route from a world scope with a declared condition edge',
            err.E_CAPABILITY_UNGRANTED)
    require(endpoint in requests, path, 'unexpected or already connected inlet', err.E_CAPABILITY_UNGRANTED)
    request = requests.pop(endpoint)
    require(policy == request['policy'], path, 'projection differs from requested policy',
            err.E_CAPABILITY_UNGRANTED)
    pair = bindings.grants.get((source, endpoint, channel, policy, edge))
    require(type(pair) in (list, tuple) and len(pair) == 2 and all(isinstance(g, Mapping) for g in pair)
            and [g.get('action') for g in pair] == ['PROJECT_OUT', 'INGEST'],
            path, 'no paired host permission for route', err.E_CAPABILITY_UNGRANTED)
    return request, pair


def select_tasks(pkg, preset, resolver, levels, path):
    """Select fallback rules only at assembly, never after a runner failure."""
    tasks = {task['id']: task for task in pkg.get('semantic_tasks', [])}
    rules = {rule['id']: rule for rule in pkg.get('rules', [])}
    selected, fallback = [], {}
    for name in preset.get('attach_tasks', []):
        spec = lookup(tasks, name, path)
        resolver.contract(spec['contract_ref'], pkg['package']['id'], spec['level'], path)
        route = spec.get('on_missing_host_cap', {'mode': 'required'})
        if route['mode'] == 'optional_degradable':
            alternate = lookup(rules, route['fallback'], path)
            require(all(set(effect) == {'transform'} for effect in alternate['effects']), path,
                    'fallback must be deterministic', err.E_ILLEGAL_ISOLATION_DOWNGRADE)
        if spec['level'] in levels:
            selected.append(spec)
        else:
            require(route['mode'] == 'optional_degradable', path,
                    'required execution level unavailable', err.E_ILLEGAL_ISOLATION_DOWNGRADE)
            fallback[name] = route['fallback']
    return selected, fallback
