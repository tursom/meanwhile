"""One-way rewrite of v6 facts. Deliberately not imported by the engine."""

from copy import deepcopy

from type_modules import builtin_definitions


NATIVE = {'Character', 'Scene', 'Item', 'Facility', 'Event', 'LocatedIn', 'Carries', 'Placed',
          'PartOf', 'Passage', 'Gaze', 'Feelings', 'Participated', 'Witnessed'}
TYPES = {key: 'core.' + key for key in ('Text', 'Boolean', 'Enum', 'Integer', 'ItemRef', 'CharacterRef')}
TYPES.update({key: 'std.' + key for key in ('Resource', 'Bounded', 'Percentage')})


def _kind(name):
    if '.' in name:
        return name
    return ('core.' if name in NATIVE else 'graph.') + name


def _profile(profile, story_id):
    memories = profile['by_origin']
    if story_id == 'old-town':
        profile['by_origin'] = {f'{story_id}:{key}': value for key, value in memories.items()}


def _attributes(record):
    for field in record.get('extensions', {}).values():
        field['type'] = TYPES[field['type']]
    if record.get('intimacy'):
        _attributes(record['intimacy'])


def _graph_entry(group, entry):
    if entry is None:
        return
    if group in ('nodes', 'edges'):
        entry['type'] = _kind(entry['type'])
    elif group in ('node_types', 'edge_types'):
        if group == 'edge_types':
            for side in ('source', 'target'):
                entry[side] = _kind(entry[side])
        for spec in entry.get('fields', {}).values():
            spec['type'] = TYPES.get(spec['type'], spec['type'])
    elif group == 'projections':
        entry['edges'] = [_kind(edge) for edge in entry['edges']]
    elif group == 'rules':
        entry['target'] = _kind(entry['target'])


def _graph(graph):
    for group, entries in graph.items():
        for entry in entries.values():
            _graph_entry(group, entry)
        if group in ('node_types', 'edge_types'):
            graph[group] = {_kind(k): v for k, v in entries.items()}
            if len(graph[group]) != len(entries):
                raise ValueError('图声明升级后重名')


def _rules(packs):
    for pack in packs:
        if pack['ir'] != 'story.rules/1':
            raise ValueError('未知规则包版本')
        pack['ir'] = 'story.rules/2'
        for rule in pack['rules']:
            selector = rule['select']
            if selector == 'Character':
                rule['select'] = 'core.Character'
            else:
                selector['type'] = _kind(selector['type'])


def _definitions(data):
    # Upgrade the engine contract, retaining the pinned package and branch definitions.
    native = builtin_definitions()
    data['structs'] = native['structs']
    for edge in data['edges'].values():
        for side in ('source', 'target'):
            edge[side] = _kind(edge[side])
    for key, value in native['types'].items():
        data['types'].setdefault(key, value)


def record_path(path):
    if path.startswith(('graph/node_types/', 'graph/edge_types/')):
        group, key = path.rsplit('/', 1)
        return group + '/' + _kind(key)
    return path


def convert_record(path, value, story_id):
    value = deepcopy(value)
    group = path.partition('/')[0]
    if group == 'profile':
        _profile(value, story_id)
    elif group in ('characters', 'scenes', 'relationships', 'items'):
        _attributes(value)
    elif group == 'graph':
        _graph_entry(path.split('/')[1], value)
    elif path == 'definitions':
        _definitions(value)
    elif path == 'rulesets':
        _rules(value)
    return value


def convert_frame(frame):
    if frame['schema_version'] != 6:
        raise ValueError('只支持 v6 快照')
    frame['schema_version'] = 7
    _attributes(frame['world'])
    _graph(frame['turn'].get('graph', {}))
    if '$blocks' in frame:
        return
    for group in ('characters', 'items', 'relationships', 'scenes'):
        for obj in frame[group].values():
            _attributes(obj)
            if group == 'characters':
                _profile(obj['profile'], frame['story_id'])
    _definitions(frame['definitions'])
    _rules(frame.setdefault('rulesets', []))
    _graph(frame.setdefault('graph', {}))
    frame.setdefault('tracking', {'turn': 0, 'stamps': {}})
