"""Check a complete custom source against the selected branch head, without executing it."""
from graphlib import CycleError, TopologicalSorter
import re

from pydantic import ValidationError

from meanwhile.contracts import CompiledSummary, ErrorCode, Value
from meanwhile.contracts.protocol import finite_float
from meanwhile.contracts.studio import StudioConfig

from .workspace import MeanwhileError


_IMPLICIT = {'scope': 'str', 'branch': 'str', 'revision': 'int', 'selection': 'ref'}


def _invalid(detail):
    raise MeanwhileError(ErrorCode.SCHEMA_INVALID, detail)


def _compatible(actual, expected):
    return (actual == expected or actual == 'ref' and expected.startswith('ref(')
            or actual.startswith('ref(') and expected in ('ref', 'ref(any)'))


def _literal(value, kind, enums):
    """Mirror buildArgs acceptance, but never replace a literal with its converted value."""
    if kind.startswith('optional('):
        return (value is None or value == {'t': 'null'} or value == {'t': 'null', 'v': None}
                or _literal(value, kind[9:-1], enums))
    if isinstance(value, dict):
        try:
            tagged = Value.model_validate(value)
        except ValidationError:
            return False
        if tagged.t == 'ref':
            ref = tagged.v
            if ref.origin == 'persistent' and not ref.scope.strip():
                return False
            return bool(ref.id.id.strip() and _compatible(f'ref({ref.id.kind})', kind))
        if tagged.t == 'list' and kind.startswith('list('):
            return _literal(value['v'], kind, enums)
        if tagged.t == 'str' and kind in enums:
            return tagged.v in enums[kind].values
        return tagged.t == kind
    if kind.startswith('list('):
        return isinstance(value, list) and all(_literal(item, kind[5:-1], enums) for item in value)
    if kind in enums:
        return value in enums[kind].values
    if kind.startswith('ref(') or kind == 'ref':
        if not isinstance(value, str):
            return False
        if kind in ('ref', 'ref(any)'):
            value = value.removeprefix('edge:')
        return bool(value.strip())
    if kind == 'str':
        return isinstance(value, str)
    if kind == 'bool':
        return type(value) is bool or value in ('true', 'false')
    if kind == 'int':
        if isinstance(value, str) and re.fullmatch(r'[+-]?[0-9]+', value):
            return abs(float(value)) < 2**53
        return type(value) is int
    if kind == 'float':
        if isinstance(value, str):
            if not re.fullmatch(r'[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?', value.strip(), re.ASCII):
                return False
            value = float(value)
        try:
            finite_float(value)
            return True
        except ValueError:
            return False
    if kind == 'decimal':
        return isinstance(value, str) and re.fullmatch(r'[+-]?[0-9]+(?:\.[0-9]+)?', value.strip())
    if kind == 'rational':
        return isinstance(value, str) and re.fullmatch(r'[+-]?[0-9]+(?:\s*/\s*0*[1-9][0-9]*)?', value.strip())
    return False


def validate_override(config: StudioConfig, schema: CompiledSummary):
    """Validate references in their mount environment, not just the global registry."""
    pages = config['workspace']['pages']
    variables = config.get('variables', {})
    modules = config.get('modules', {})
    actions = config.get('actions', {})
    unused_modules, unused_actions = set(modules), set(actions)

    def resolve(registry, key):
        local = key.removeprefix(config['id'] + ':')
        if local not in registry:
            _invalid(f'unknown Studio reference: {key}')
        return local

    def check(signature, values, env, *, complete=False):
        if complete and signature.keys() - values.keys():
            _invalid('missing Studio parameters: ' + ', '.join(sorted(signature.keys() - values.keys())))
        for key, value in values.items():
            if key not in signature:
                _invalid(f'unknown Studio parameter: {key}')
            kind = signature[key]
            if isinstance(value, str) and value.startswith('$'):
                if value.startswith('$row.'):
                    continue  # No result field types in CompiledSummary; checked on click.
                actual = env.get(value[1:])
                expected = kind[9:-1] if kind.startswith('optional(') else kind
                if actual is None or not (_compatible(actual, expected) or actual == 'str' and expected in schema.enums):
                    _invalid(f'incompatible Studio binding: {key} expects {kind}, got {value}')
            elif not _literal(value, kind, schema.enums):
                _invalid(f'invalid Studio literal: {key} expects {kind}')

    def query(source, env):
        op = source['op']
        if op in schema.ops.actions or (op in schema.ops.queries) == (op in schema.views):
            _invalid(f'not a read-only query or view: {op}')
        signature = schema.ops.queries[op] if op in schema.ops.queries else schema.views[op]
        check(signature, source.get('params', {}), env, complete=True)

    def environment(specs, outer):
        env = outer | {key: spec['type'] for key, spec in specs.items()}
        dependencies = {}
        for key, spec in specs.items():
            if source := spec.get('options_from'):
                query(source, env)
                dependencies[key] = [v[1:] for v in source.get('params', {}).values()
                                     if isinstance(v, str) and v.startswith('$')]
        try:
            TopologicalSorter(dependencies).prepare()
        except CycleError:
            _invalid('cyclic Studio options')
        return env

    def action(preset, env, bind=None):
        if isinstance(preset, str):
            name = resolve(actions, preset)
            unused_actions.discard(name)
            preset = actions[name]
        op = preset['op']
        if op not in schema.ops.actions or op in schema.ops.queries or op in schema.views:
            _invalid(f'not an action: {op}')
        defaults = preset.get('defaults', {}) | (bind or {})
        if not set(preset.get('hidden_params', ())).issubset(defaults):
            _invalid(f'hidden parameters without defaults: {op}')
        check(schema.ops.actions[op].params, defaults, env)

    def open_page(ref, env, *, initial=False):
        key = ref['page']
        page = {} if key in ('builtin.atlas', 'builtin.raw_workbench', 'builtin.world_graph') else pages[resolve(pages, key)]
        specs = page.get('params', {})
        params = ref.get('params' if initial else 'bind', {})
        if initial and any(name not in params and 'default' not in spec for name, spec in specs.items()):
            _invalid(f'missing default tab parameter: {key}')
        check({name: spec['type'] for name, spec in specs.items()}, params, env)

    def module(item, env):
        if isinstance(item, str):
            name = resolve(modules, item)
            unused_modules.discard(name)
            item = modules[name]
        if item['kind'] == 'form':
            action(item['action'], env)
            return
        if item['kind'] == 'custom':
            for source in item.get('sources', {}).values():
                query(source, env)
            for value in item.get('params', {}).values():
                if isinstance(value, str) and value.startswith('$'):
                    if value.startswith('$row.') or value[1:] not in env:
                        _invalid(f'incompatible Studio binding: custom param got {value}')
            for preset in item.get('actions', {}).values():
                action(preset, env)
            return
        if item['kind'] == 'world_graph':
            flt = item.get('filter', {})
            for key in ('node_comps', 'exclude_node_comps', 'edge_comps', 'exclude_edge_comps'):
                for comp in flt.get(key, ()):
                    if comp not in schema.schemas:
                        _invalid(f'unknown component in world_graph filter: {comp}')
            if 'seed' in flt:
                check({'seed': 'ref(node)'}, {'seed': flt['seed']}, env)
            if 'click_set_var' in item and item['click_set_var'] not in variables:
                _invalid('click target is not a global variable')
            if 'click_open_page' in item:
                open_page(item['click_open_page'], env)
            return
        query(item['source'], env)
        viz = item['viz']
        for field in viz.get('columns', viz.get('fields', [])):
            if 'click_set_var' in field and field['click_set_var'] not in variables:
                _invalid('click target is not a global variable')
            if 'click_open_page' in field:
                open_page(field['click_open_page'], env)
        if viz['type'] in ('graph', 'dag'):
            if 'click_set_var' in viz and viz['click_set_var'] not in variables:
                _invalid('click target is not a global variable')
            if 'click_open_page' in viz:
                open_page(viz['click_open_page'], env)
        for row in viz.get('row_actions', []):
            action(row['action'], env, row.get('bind'))

    def layout(node, env):
        for child in node['children']:
            if 'module' in child:
                module(child['module'], env)
            else:
                layout(child, env)

    globals_ = environment(variables, _IMPLICIT)
    for page in pages.values():
        if 'layout' in page:
            env = environment(page.get('params', {}), globals_)
            for preset in page.get('toolbar', []):
                action(preset, env)
            layout(page['layout'], env)
    for tab in config['workspace']['default_tabs']:
        open_page(tab, globals_, initial=True)
    for window in config.get('tool_windows', []):
        if 'module' in window:
            module(window['module'], globals_)
    for name in sorted(unused_modules):
        module(modules[name], globals_)
    for name in sorted(unused_actions):
        action(actions[name], globals_)
