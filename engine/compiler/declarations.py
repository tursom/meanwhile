"""Validate the complete linked catalog, including templates not instantiated here."""

from . import canonical, errors as err, expressions, schema
from .checker import require
from .expander import _lineage, _references
from .resolver import lookup


def trigger(value, path):
    if isinstance(value, str):
        require(value in ('explicit', 'explicit_query_only', 'explicit_recall'), path, 'unknown trigger')
        return {'kind': 'explicit'}
    return value


def _shape(item, required, optional, path):
    missing = set(required.split()) - item.keys()
    extra = item.keys() - set(required.split()) - set(optional.split())
    if missing or extra:
        require(False, err.child(path, min(missing or extra)), 'missing or inapplicable declaration field')


def _transform(item, path):
    common = 'id op selector policy '
    optional = 'limits conservation trigger trigger_transition'
    require(not ('trigger' in item and 'trigger_transition' in item), path, 'duplicate trigger')
    op, mode = item['op'], item.get('mode')
    if op == 'Merge':
        edge = 'link_edge' if item.get('policy') == 'history_preserving_supersede' else 'conflict_edge'
        require(item.get('policy') in ('history_preserving_supersede', 'coexist_conflict'),
                path + '/policy', 'unknown merge policy', err.E_INVALID_TRANSFORM_MODE)
        _shape(item, common + edge, optional, path)
    elif op == 'Collapse' and mode in ('lossy_summary', 'edge_reduction'):
        _shape(item, 'id op selector mode target_type', optional, path)
    elif op == 'Expand' and mode == 'semantic_reconstruct':
        _shape(item, 'id op selector mode task audit_tag', 'limits conservation', path)
    elif (op, mode) in (('Collapse', 'lossless_pack'), ('Expand', 'verified_decompress')):
        _shape(item, common + 'mode limits', optional, path)
        require(item['policy'] == dict(codec='zstd', digest='sha256', digest_field='unpacked_cid'),
                path + '/policy', 'invalid codec policy', err.E_INVALID_TRANSFORM_MODE)
    else:
        require(False, path + '/op', 'unsupported transform', err.E_INVALID_TRANSFORM_MODE)
    require(not item.get('conservation'), path + '/conservation', 'managed transfer unavailable',
            err.E_CONSERVATION_UNDECLARED)


def check_package(resolver, owner):
    pkg = resolver.packages[owner]
    root = '/packages/' + owner
    tables = ('types', 'slots', 'metrics', 'projections', 'arbitrations', 'transforms', 'semantic_tasks', 'rules')
    index = {table: {r['id']: r for r in pkg.get(table, [])} for table in tables}
    for i, name in enumerate(pkg.get('audit_tags', [])):
        require(name not in index['types'], f'{root}/audit_tags/{i}', 'duplicate type', err.E_AMBIGUOUS_SYMBOL)
        index['types'][name] = {'kind': 'AuditTag'}

    def local(table, name, path, *kinds):
        require('.' not in name, path, 'reference must be local', err.E_CROSS_SCOPE_DIRECT_REF)
        entry = lookup(index[table], name, path)
        if kinds:
            require(entry.get('kind', entry.get('type')) in kinds, path, 'wrong declaration kind',
                    err.E_TYPE_MISMATCH)
        return entry

    def event(spec, path):
        t = trigger(spec, path)
        if t['kind'] == 'frame':
            local('projections', t['projection'], path + '/projection')
        elif t['kind'] == 'hysteresis':
            local('metrics', t['metric'], path + '/metric', 'Gauge')
        elif t['kind'] == 'transition':
            metric = local('metrics', t['metric'], path + '/metric', 'Derived')
            states = {row[2] for row in metric['states']}
            for side in ('from', 'to'):
                require(t[side] in states, path + '/' + side, 'unknown state', err.E_UNRESOLVED_SYMBOL)
            require(t['from'] != t['to'], path, 'empty transition', err.E_TYPE_MISMATCH)

    parameters = pkg.get('parameters', {})

    def references(row, path):
        for name, p in _references(row, path):
            spec = lookup(parameters, name, p)
            kinds = ('Integer',) if p.endswith('/param') else ('Integer', 'Boolean')
            require(spec['type'] in kinds, p, 'wrong parameter type', err.E_TYPE_MISMATCH)

    slots = {k: k for k in index['slots']}
    metrics = {k: k for k in index['metrics']}
    # Bind syntax and names here; actual values, ranges and units are instance-specific.
    params = {k: v.get('default', True if v['type'] == 'Boolean' else 1) for k, v in parameters.items()}
    for table in tables:
        for i, row in enumerate(pkg.get(table, [])):
            p = f'{root}/{table}/{i}'
            references(row, p)
            for key in ('expr', 'weight_expr', 'score_expr', 'eligibility_expr', 'guard_expr', 'trigger_expr'):
                if key in row:
                    at = p + '/' + key
                    ast = expressions._syntax(row[key], slots=slots, metrics=metrics, params=params, path=at)
                    expected = bool if key in ('eligibility_expr', 'guard_expr', 'trigger_expr') else int
                    require(expressions._check(ast, at, fields=index['slots']) is expected, at,
                            'wrong expression result type', err.E_TYPE_MISMATCH)
            if 'trigger' in row:
                event(row['trigger'], p + '/trigger')
            if 'trigger_transition' in row:
                event(dict(kind='transition', **row['trigger_transition']), p + '/trigger_transition')
            if table in ('slots', 'metrics'):
                require(row['id'] not in ('true', 'false', 'True', 'False', 'and', 'or', 'not'),
                        p + '/id', 'reserved expression name', err.E_AMBIGUOUS_SYMBOL)
                if 'axis' in row:
                    local('metrics', row['axis'], p + '/axis', 'Counter')
            if table == 'slots':
                if row['kind'] == 'FrameText':
                    _shape(row, 'id kind max_utf8_bytes', '', p)
                    require(1 <= row['max_utf8_bytes'] <= canonical.MAX_FRAME_TEXT_BYTES, p + '/max_utf8_bytes',
                            'invalid frame text bound', err.E_BUDGET_EXCEEDED)
                elif row['kind'] == 'Integer':
                    _shape(row, 'id kind min max', 'unit axis', p)
                    require(row['min'] <= row['max'], p + '/max', 'reversed bounds', err.E_TYPE_MISMATCH)
                else:
                    _shape(row, 'id kind', '', p)
            elif table == 'metrics':
                if 'source' in row:
                    local('metrics', row['source'], p + '/source', 'Gauge')
                if 'target' in row:
                    local('types', row['target'], p + '/target', 'Node', 'Edge')
                    for j, name in enumerate(row.get('fields', [])):
                        local('slots', name, f'{p}/fields/{j}', 'Integer', 'Boolean')
                    require(len({s[2] for s in row['states']}) == len(row['states']), p + '/states',
                            'duplicate state', err.E_AMBIGUOUS_SYMBOL)
            elif table == 'projections':
                levels = row['lod_levels']
                require(levels and len({r['name'] for r in levels}) == len(levels), p + '/lod_levels',
                        'empty or duplicate levels')
                for j, level in enumerate(levels):
                    for k, name in enumerate(level['fields']):
                        local('slots', name, f'{p}/lod_levels/{j}/fields/{k}', 'Integer', 'Boolean', 'FrameText')
            elif table == 'arbitrations':
                local('metrics', row['capacity_metric'], p + '/capacity_metric', 'Gauge')
                policy = {'single_focus_preempt': 'preempt_threshold release_to request',
                          'multi_slot_preempt': 'preempt_threshold', 'proportional_share': 'remainder'}
                require(row['mode'] in policy, p + '/mode', 'unknown arbitration')
                _shape(row, 'id mode capacity_metric score_expr ' + policy[row['mode']], '', p)
            elif table == 'transforms':
                _transform(row, p)
                local('slots', row['selector'], p + '/selector', 'Selector')
                for field in ('link_edge', 'conflict_edge', 'target_type', 'audit_tag'):
                    if field in row:
                        kind = 'AuditTag' if field == 'audit_tag' else 'Edge'
                        if row.get('mode') == 'lossy_summary':
                            kind = 'Node'
                        local('types', row[field], p + '/' + field, kind)
                if 'task' in row:
                    task = local('semantic_tasks', row['task'], p + '/task')
                    require(task.get('reducer') == row['id'], p + '/task', 'mismatched task reducer',
                            err.E_INVALID_TRANSFORM_MODE)
            elif table == 'semantic_tasks':
                resolver.contract(row['contract_ref'], owner, row['level'], p + '/contract_ref')
                require('projection' in row, p + '/projection', 'missing projection')
                local('projections', row['projection'], p + '/projection')
                require(('reducer' in row) != ('append_to' in row), p, 'expected one result binding')
                require(('trigger' in row) != ('trigger_expr' in row), p, 'expected one trigger')
                require(row.get('audit_tags_allowed'), p + '/audit_tags_allowed', 'missing audit tags')
                for j, tag in enumerate(row['audit_tags_allowed']):
                    local('types', tag, f'{p}/audit_tags_allowed/{j}', 'AuditTag')
                if 'append_to' in row:
                    local('slots', row['append_to'], p + '/append_to', 'Journal')
                else:
                    x = local('transforms', row['reducer'], p + '/reducer')
                    require(x.get('task', row['id']) == row['id'], p + '/reducer', 'wrong reconstruction task',
                            err.E_INVALID_TRANSFORM_MODE)
                fallback = row.get('on_missing_host_cap', {}).get('fallback')
                if fallback:
                    local('rules', fallback, p + '/on_missing_host_cap/fallback')
            elif table == 'rules':
                for j, effect in enumerate(row['effects']):
                    if 'bind' in effect or 'append_to' in effect:
                        at = f'{p}/effects/{j}'
                        t = trigger(row['trigger'], p + '/trigger')
                        require(t['kind'] == 'frame', at, 'field capture requires a frame')
                        levels = index['projections'][t['projection']]['lod_levels']
                        if 'bind' in effect:
                            name = effect['from_field']
                            source = local('slots', name, at + '/from_field', 'Integer', 'Boolean', 'FrameText')
                            target = local('slots', effect['bind'], at + '/bind', source['kind'])
                            required = levels[:1] if source['kind'] == 'FrameText' else levels
                            require(all(name in level['fields'] for level in required), at + '/from_field',
                                    'binding reads field absent from frame', err.E_CAPABILITY_UNGRANTED)
                            if source['kind'] == 'FrameText':
                                require(source['max_utf8_bytes'] <= target['max_utf8_bytes'], at,
                                        'narrower frame text binding', err.E_TYPE_MISMATCH)
                            if source['kind'] == 'Integer':
                                require('axis' not in source and 'axis' not in target and
                                        source.get('unit') == target.get('unit') and
                                        target['min'] <= source['min'] <= source['max'] <= target['max'],
                                        at, 'incompatible frame binding', err.E_TYPE_MISMATCH)
                            continue
                        local('slots', effect['append_to'], at + '/append_to', 'Journal')
                        fields = set(effect['fields'])
                        require(len(fields) == len(effect['fields']), at + '/fields', 'duplicate journal field')
                        for k, name in enumerate(effect['fields']):
                            slot = local('slots', name, f'{at}/fields/{k}', 'Integer', 'Boolean', 'FrameText')
                            required = levels[:1] if slot['kind'] == 'FrameText' else levels
                            require(all(name in level['fields'] for level in required), at + '/fields',
                                    'journal reads fields absent from frame', err.E_CAPABILITY_UNGRANTED)
                        require(effect['max_entries'] > 0, at + '/max_entries', 'expected positive journal limit')
                        continue
                    key, name = next(iter(effect.items()))
                    local('transforms' if key == 'transform' else 'semantic_tasks', name, f'{p}/effects/{j}/{key}')
    for kind, fields in pkg.get('prior_slots', {}).items():
        for i, name in enumerate(fields):
            local('slots', name, f'{root}/prior_slots/{kind}/{i}', 'Text')
    presets = pkg.get('presets', {})
    for name, preset in presets.items():
        p = f'{root}/presets/{name}'
        lineage = list(_lineage(presets, name))
        base = lineage[0][1].get('scope_kind')
        require(base and preset.get('scope_kind', base) == base, p + '/scope_kind', 'missing or changed scope kind')
        seen = set()
        for ancestor, definition in lineage:
            for field, values in definition.items():
                if field == 'capability_requests' or field.startswith(('attach_', 'add_')):
                    at = f'{root}/presets/{ancestor}/{field}'
                    require('extends' not in definition or not field.startswith('attach_'), at,
                            'derived presets may only append attachments')
                    for j, value in enumerate(values):
                        entry = value['slot'] if field == 'capability_requests' else value
                        ref = field.replace('add_', 'attach_', 1), entry
                        require(ref not in seen, f'{at}/{j}', 'duplicate inherited binding', err.E_AMBIGUOUS_SYMBOL)
                        seen.add(ref)
        for key, value in preset.get('params', {}).items():
            at = f'{p}/params/{key}'
            spec = lookup(parameters, key, at)
            require(spec.get('overridable', True), at, 'locked parameter')
            schema._parameter_value(spec, value, at)
        for i, req in enumerate(preset.get('capability_requests', [])):
            at = f'{p}/capability_requests/{i}'
            references(req, at)
            projection = local('projections', req['projection'], at + '/projection')
            require(req['action'] == 'INGEST' and projection.get('direction', 'inbound') == 'inbound',
                    at, 'invalid inbound request', err.E_CAPABILITY_UNGRANTED)
        for kind in schema.ATTACHMENTS:
            for prefix in ('add_', 'attach_'):
                for i, key in enumerate(preset.get(prefix + kind, [])):
                    local('semantic_tasks' if kind == 'tasks' else kind, key, f'{p}/{prefix}{kind}/{i}')
