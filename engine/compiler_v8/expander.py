"""Single-parent, additive preset expansion. Symbol binding stays in the resolver."""

from copy import deepcopy
import re

from . import errors as err, schema
from .errors import Diagnostic, VerifierError, child


MAX_DEPTH = 32
MAX_INSTANCES = 4096
_PARAM = re.compile(r'\$([A-Za-z][A-Za-z0-9_]*)')
_FIELDS = ('capability_requests',) + tuple(prefix + k for prefix in ('attach_', 'add_')
                                           for k in schema.ATTACHMENTS)


def _fail(path, message, code=err.E_INVALID_SCHEMA):
    raise VerifierError(Diagnostic('expand', path, code, message))


def _lineage(presets, name):
    chain = {}
    path = child('/presets', name)
    while name is not None:
        if name in chain:
            _fail(path, 'preset inheritance cycle', err.E_CYCLIC_DEPENDENCY)
        if name not in presets:
            _fail(path, 'unknown preset', err.E_UNRESOLVED_SYMBOL)
        if len(chain) >= MAX_DEPTH:
            _fail(path, 'preset depth limit', err.E_BUDGET_EXCEEDED)
        preset = chain[name] = presets[name]
        path = child('/presets', name) + '/extends'
        name = preset.get('extends')
    return reversed(chain.items())


def _references(value, path):
    if type(value) is dict:
        for key, entry in value.items():
            p = child(path, key)
            if key == 'param':
                yield entry, p
            else:
                yield from _references(entry, p)
    elif type(value) is list:
        for i, entry in enumerate(value):
            yield from _references(entry, child(path, i))
    elif type(value) is str:
        for match in _PARAM.finditer(value):
            yield match[1], path


def _used_parameters(package, flat):
    selected = {k: set(flat['attach_' + k]) for k in schema.ATTACHMENTS}
    selected['projections'].update(r['projection'] for r in flat['capability_requests'])
    for task in package.get('semantic_tasks', []):
        if task['id'] in selected['tasks']:
            fallback = task.get('on_missing_host_cap', {}).get('fallback')
            if fallback:
                selected['rules'].add(fallback)
    used = set()
    for name, path in _references(flat['capability_requests'], '/capability_requests'):
        if name not in flat['params']:
            _fail(path, 'unknown or missing parameter: ' + name)
        used.add(name)
    for kind, names in selected.items():
        table = 'semantic_tasks' if kind == 'tasks' else kind
        seen = set()
        for i, spec in enumerate(package.get(table, [])):
            if spec['id'] not in names:
                continue
            if spec['id'] in seen:
                _fail(f'/{table}/{i}/id', 'ambiguous attachment', err.E_AMBIGUOUS_SYMBOL)
            seen.add(spec['id'])
            for name, path in _references(spec, f'/{table}/{i}'):
                if name not in flat['params']:
                    _fail(path, 'unknown or missing parameter: ' + name)
                used.add(name)
    return used


def expand(package: dict, preset_name: str, overrides: dict, *, trace=None) -> dict:
    """Return detached lists and actual parameters; never rewrite expressions."""
    if type(package) is not dict or type(preset_name) is not str or type(overrides) is not dict:
        _fail('', 'expected package dict, preset name and overrides dict')
    try:
        schema._check_tree(package)
        schema._package(package, '')
        schema._check_tree(preset_name, path='/preset')
        schema._name(preset_name, '/preset')
        schema._check_tree(overrides, path='/overrides')
        schema._mapping(schema._scalar)(overrides, '/overrides')
    except VerifierError as exc:
        raise VerifierError(*(Diagnostic('expand', d.path, d.code, d.message)
                              for d in exc.diagnostics)) from None
    parameters = package.get('parameters', {})
    params = {k: spec['default'] for k, spec in parameters.items() if 'default' in spec}
    supplied = {}

    def apply(values, path):
        for name, value in values.items():
            p = child(path, name)
            if name not in parameters:
                _fail(p, 'unknown parameter')
            spec = parameters[name]
            if not spec.get('overridable', True):
                _fail(p, 'parameter is not overridable')
            schema._parameter_value(spec, value, p, _fail)
            params[name] = value
            supplied[name] = p

    flat = {'params': params, 'capability_requests': []}
    flat.update(('attach_' + k, []) for k in schema.ATTACHMENTS)
    seen = set()
    for name, preset in _lineage(package.get('presets', {}), preset_name):
        path = child('/presets', name)
        if trace is not None:
            trace.setdefault('preset_chain', []).append(name)
        if 'scope_kind' not in flat:
            if 'scope_kind' not in preset:
                _fail(path + '/scope_kind', 'missing root scope kind')
            flat['scope_kind'] = preset['scope_kind']
        elif preset.get('scope_kind', flat['scope_kind']) != flat['scope_kind']:
            _fail(path + '/scope_kind', 'cannot change inherited scope kind')
        apply(preset.get('params', {}), path + '/params')
        for field in _FIELDS:
            if field not in preset:
                continue
            if field.startswith('attach_') and 'extends' in preset:
                _fail(child(path, field), 'use add_* on a derived preset')
            target = field.replace('add_', 'attach_', 1)
            for i, entry in enumerate(preset[field]):
                key = entry['slot'] if field == 'capability_requests' else entry
                p = child(child(path, field), i)
                if (target, key) in seen:
                    _fail(p, 'duplicate attachment or slot', err.E_AMBIGUOUS_SYMBOL)
                if len(seen) >= MAX_INSTANCES:
                    _fail(p, 'attachment limit', err.E_BUDGET_EXCEEDED)
                seen.add((target, key))
                flat[target].append(deepcopy(entry))
    apply(overrides, '/overrides')
    if trace is not None:
        trace['parameter_sources'] = {key: supplied.get(key, f'/parameters/{key}/default') for key in params}
    used = _used_parameters(package, flat)
    for name, path in supplied.items():
        # Opaque text can be consumed outside the expression language.
        if name not in used and parameters[name]['type'] not in ('String', 'Text'):
            _fail(path, 'unused parameter override')
    schema._check_tree(flat, 'expand')
    return flat
