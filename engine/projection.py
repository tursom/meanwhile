"""Project known facts first, then select and format a deterministic player view."""

from typing import get_args

import scenes
import setting
from contracts import RULES
from properties import properties
from property_types import Importance


def _candidates(state, who, graph):
    view = scenes.view(state, who, graph)
    me = 'character:' + who
    here = 'scene:' + view['scene']
    held = {'item:' + key for key in state['characters'][who]['inventory']}
    names = {'world': '世界', here: view['name']}
    for key in view['people']:
        names['character:' + key] = state['characters'][key]['profile']['identity']['name']
    for key in set(view['items']) | set(state['characters'][who]['inventory']):
        names['item:' + key] = state['items'][key]['name']
    local = set(names)
    local.update(f"facility:{view['scene']}:{key}" for key in view['facilities'] or {})
    endpoints = {}
    for key in state['relationships']:
        source, target = ('character:' + person for person in key.split('->'))
        if source in local and target in local:
            ref = 'relationship:' + key
            endpoints[ref] = source, target
            names[ref] = names[source] + ' → ' + names[target]
            local.add(ref)
    # A custom object is local only via a direct active link, never transitive reachability.
    data = state['graph']
    for key, edge in data['edges'].items():
        if not edge['enabled']:
            continue
        ref = 'edge:' + key
        source, target = endpoints[ref] = edge['source'], edge['target']
        names[ref] = key
        for a, b in ((source, target), (target, source)):
            if a in (me, here) and b.startswith('node:'):
                local.add(b)
    for key in data['nodes']:
        names['node:' + key] = key
    for owner in sorted(names):
        source, target = endpoints.get(owner, (None, None))
        for prop in properties(state, owner):
            audience = prop.audience
            if audience == 'hidden':
                continue
            if audience == 'self' and owner != me and owner not in held:
                continue
            if audience == 'source' and me != source or audience == 'target' and me != target:
                continue
            if audience == 'endpoints' and me not in (source, target):
                continue
            if audience == 'observable' and owner not in local and not (source in local and target in local):
                continue
            if prop.type in ('core.ItemRef', 'core.CharacterRef'):
                ref = prop.type.removeprefix('core.').removesuffix('Ref').lower() + ':' + prop.value
                if ref not in local:
                    continue
                display = names[ref]
            else:
                display = prop.value
            yield prop, names[owner], display


def _format(prop, value, currency, brief):
    style = 'text'
    if prop.type == 'std.Money':
        style, text = 'amount', f'{value:,} {currency}'
    elif type(value) is bool:
        text = '是' if value else '否'
    elif prop.type == 'social.Willingness':
        text = {'willing': '愿意', 'unsure': '迟疑', 'unwilling': '不愿意', 'pause': '暂停'}[value]
    elif type(value) is int and prop.maximum is not None and prop.minimum is not None and prop.maximum > prop.minimum:
        style = 'bar'
        text = f'{value}{prop.unit}' if prop.unit == '%' and prop.maximum == 100 else f'{value}/{prop.maximum}{prop.unit}'
        if not brief:
            filled = round(10 * (value - prop.minimum) / (prop.maximum - prop.minimum))
            spec = RULES.types.get(prop.type)
            labels = spec.thresholds if spec else {}
            suffix = next((labels[n] for n in sorted(labels, reverse=True) if n <= value), '')
            text = f"{'█' * filled}{'░' * (10 - filled)} {text} {suffix}".rstrip()
    else:
        text = f'{value}{prop.unit}'
    if prop.remaining_minutes is not None:
        text += f'（剩余 {prop.remaining_minutes} 分钟）'
    return style, text


def panel(state, *, observer=None, brief=False, graph=None):
    who = state['controlled_id'] if observer is None else observer
    me = 'character:' + who
    currency = setting.world(state['world_id']).currency
    rows = []
    for prop, name, value in _candidates(state, who, graph):
        if prop.importance == 'none' or brief and prop.importance == 'low':
            continue
        style, text = _format(prop, value, currency, brief)
        rows.append({'owner': prop.owner, 'key': prop.key, 'group': name, 'label': prop.label,
                     'value': text, 'style': style, 'importance': prop.importance})
    priority = get_args(Importance)
    rows.sort(key=lambda row: (priority.index(row['importance']), row['owner'] != me, row['owner'], row['key']))
    if brief:
        return [row for i, row in enumerate(rows) if i < 12 or row['importance'] in ('critical', 'high')]
    return rows
