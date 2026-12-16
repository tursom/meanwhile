"""Read-only descriptors for the exact snapshot returned by Studio."""

from typing import Any, Literal

from pydantic import BaseModel

from worldgraph import graph_objects
from . import studio_operations, studio_views


class Collection(BaseModel):
    id: str
    path: list[str]
    shape: Literal['map', 'list', 'record']
    label: str
    titleField: str | None = None
    typeField: str | None = None


class ObjectRef(BaseModel):
    path: list[str]
    ref: str
    type: str | None = None


class Binding(BaseModel):
    collection: Literal['nodes', 'edges']
    fieldPath: list[Literal['properties']]
    mode: Literal['turn']
    adapter: Literal['graph.property_edits']


class Catalog(BaseModel):
    format: Literal['studio/1']
    collections: list[Collection]
    objects: list[ObjectRef]
    bindings: list[Binding]
    operations: dict[str, Any]
    views: dict[str, Any] | None = None


LABELS = {
    'characters': '人物', 'scenes': '场景', 'passages': '通道', 'items': '物品', 'relationships': '关系',
    'world': '世界', 'facilities': '设施', 'details': '细节', 'locals': '当地人物', 'components': '组件',
    'events': '事件', 'nodes': '图节点', 'edges': '图边', 'node_types': '节点类型', 'edge_types': '边类型',
    'projections': '投影', 'rules': '图规则', 'memory': '叙述者摘要', 'pending': '场景排程', 'timers': '定时器',
    'waiting': '候场人物', 'resources': '资源', 'author': '创世', 'rulesets': '规则集', 'rewrites': '改写规则',
    'resources.events': '资源事件', 'author.rules': '创世规则', 'author.statuses': '创世状态',
    'view_widgets': '视图组件', 'evolution': '世界层', 'tracking': '追踪', 'definitions': '类型定义', 'turn': '回合',
}
RECORDS = {'world', 'memory', 'tracking', 'definitions', 'turn', 'resources', 'author', 'evolution', 'rewrites'}


def _collection(path, value, identifier, *, record=False):
    shape = 'list' if isinstance(value, list) else 'map' if isinstance(value, dict) and not record else 'record'
    label = LABELS.get(identifier, LABELS.get(path[-1], path[-1]))
    row = dict(id=identifier, path=path, shape=shape, label=label)
    if path in (['scenes'], ['items']):
        row['titleField'] = 'name'
    elif path == ['graph', 'events']:
        row['titleField'] = 'summary'
    elif path in (['graph', 'nodes'], ['graph', 'edges']):
        row['typeField'] = 'type'
    return row


def _collections(state):
    for key, value in state.items():
        if key == 'graph':
            for group, data in value.items():
                yield _collection([key, group], data, group)
        else:
            # Graph groups own their short IDs, in particular the two writable bindings.
            identifier = f'snapshot.{key}' if key in state['graph'] else key
            yield _collection([key], value, identifier, record=key in RECORDS)
        if key in ('resources', 'author', 'evolution'):
            for group, data in value.items():
                if isinstance(data, (dict, list)):
                    yield _collection([key, group], data, f'{key}.{group}', record=group == 'catalog')
    for scene, room in state['scenes'].items():
        for field in ('facilities', 'details', 'locals'):
            if isinstance(room.get(field), (dict, list)):
                yield _collection(['scenes', scene, field], room[field], f'scenes.{scene}.{field}')


def catalog(state, *, assistant=None):
    collections = list(_collections(state))
    views = studio_views.resolve(state, collections)
    if views and isinstance(views.get('labels'), dict):
        custom = views['labels']
        for row in collections:
            key = f'graph.{row["id"]}' if row['path'][:1] == ['graph'] else row['id']
            if key in custom:
                row['label'] = custom[key]
            elif row['id'] in custom:
                row['label'] = custom[row['id']]
    result = {
        'format': 'studio/1',
        'collections': collections,
        'objects': list(graph_objects(state)),
        'bindings': [dict(collection=group, fieldPath=['properties'], mode='turn', adapter='graph.property_edits')
                     for group in ('nodes', 'edges')],
        'operations': studio_operations.operations(state, assistant=assistant),
    }
    if views is not None:
        result['views'] = views
    return result
