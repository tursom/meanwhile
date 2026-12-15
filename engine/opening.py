"""Editable step-zero values. Snapshot mechanics and authority are never patch targets."""

from copy import deepcopy
import json
from typing import Literal, get_args

from pydantic import JsonValue

from contracts import for_registry
import setting


Section = Literal['characters', 'items', 'scenes', 'passages', 'relationships', 'components', 'graph', 'world', 'memory']
Patch = dict[Section, dict[str, JsonValue]]
SYSTEM = {
    'characters': {'archetype', 'capabilities'},
    'profile': {'id', 'schema_version', 'archetype'},
    'world': {'location', 'elapsed_minutes'},
    'scenes': {'last_updated'},
}


def check(patch):
    if len(json.dumps(patch, ensure_ascii=False, allow_nan=False).encode('utf-8')) > 1024 * 1024:
        raise ValueError('开局数据不能超过 1 MiB')
    for group, values in patch.items():
        if group in ('characters', 'scenes'):
            for who, data in values.items():
                if not isinstance(data, dict) or SYSTEM[group] & data.keys():
                    raise ValueError(f'{group}.{who} 不能指定系统字段或替换为非对象')
                if group == 'characters':
                    profile = data.get('profile', {})
                    if '$delete' in data or not isinstance(profile, dict) or '$delete' in profile or SYSTEM['profile'] & profile.keys():
                        raise ValueError(f'{who} 需要用选角来移除人物或替换人物卡')
        if group == 'world' and SYSTEM[group] & values.keys():
            raise ValueError('世界位置和累计时间由引擎计算')


def editable(state):
    data = {key: deepcopy(state[key]) for key in get_args(Section)}
    runtime = state.get('resources', {})
    for who, entry in runtime.get('waiting', {}).items():
        data['characters'][who] = deepcopy(entry['person'])
        if entry['components']:
            data['components']['character:' + who] = deepcopy(entry['components'])
    data['relationships'].update(deepcopy(runtime.get('waiting_relations', {})))
    for person in data['characters'].values():
        for field in SYSTEM['characters']:
            person.pop(field, None)
        for field in SYSTEM['profile']:
            person['profile'].pop(field, None)
    for room in data['scenes'].values():
        room.pop('last_updated', None)
    for field in SYSTEM['world']:
        data['world'].pop(field, None)
    return data


def _merge(target, patch, path):
    for key, value in patch.items():
        if isinstance(value, dict) and '$delete' in value:
            if len(value) != 1 or value['$delete'] is not True or key not in target:
                raise ValueError(f'无效的删除操作：{path}.{key}')
            del target[key]
        elif isinstance(value, dict):
            if not isinstance(target.get(key), dict):
                target[key] = {}
            _merge(target[key], value, f'{path}.{key}')
        else:
            target[key] = deepcopy(value)


def apply(state, patch):
    people = state['characters']
    unknown = patch.get('characters', {}).keys() - people.keys()
    if unknown:
        raise ValueError(f'开局数据引用未选人物：{sorted(unknown)}')
    for group, values in patch.items():
        _merge(state[group], values, group)
    for room in state['scenes'].values():
        room.setdefault('last_updated', 0)
    for relation in state['relationships'].values():
        if isinstance(relation, dict):
            relation.setdefault('impressions', [])
            relation.setdefault('promises', [])
    for who, edit in patch.get('characters', {}).items():
        actor = people[who]
        profile = actor['profile']
        # Keep the same origin isolation as template-based creation.
        origin = setting.origin_key(state['story_id'], state['origin'])
        if isinstance(profile.get('by_origin'), dict) and profile['by_origin'].keys() - {origin}:
            raise ValueError(f'{who} 不能写入其他起点的回忆')
        if 'body' in actor and isinstance(actor['body'], dict) and isinstance(edit.get('profile'), dict):
            appearance = edit['profile'].get('appearance')
            if isinstance(appearance, dict):
                for field, source in (('height', 'height_cm'), ('weight', 'weight_kg')):
                    if source in appearance and field not in edit.get('body', {}):
                        actor['body'][field] = (profile.get('appearance') or {}).get(source)
    # Validate nested data before expansion, spatial lookups or indexing into edited fields.
    refs = {key: set(value) for key, value in state.items() if isinstance(value, dict)}
    for_registry(state['definitions']).snapshot.model_validate(state, context=refs)
