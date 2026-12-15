"""Select and format already filtered properties for player-facing views."""

from typing import get_args

from domains import evolution_view
import setting
from observation import ObserverContext
from property_types import Importance


def _remote_names(observer):
    names = {}
    for room, people in observer.people_by_room.items():
        if room != observer.scene:
            label = observer.names['scene:' + room]
            for key, name in people.items():
                owner = 'character:' + key
                if owner != observer.me:
                    names[owner] = f'{name}（{label}）'
    return names


def turn_projection(state, graph=None):
    local = evolution_view.view(state, state['controlled_id'])
    if local and local['space'] != 'native':
        return [local['actor']], {local['actor']: local['facet']}, {}
    observer = ObserverContext(state, state['controlled_id'])
    actors = ['character:' + key for key in sorted(observer.targets['characters'])]
    names = {owner: observer.names[owner] for owner in actors}
    fields = {}
    for prop, name, value in observer.candidates():
        names[prop.owner] = name
        fields[prop.owner, prop.key] = prop, value
    names.update(_remote_names(observer))
    return actors, names, fields


def format_value(prop, value, currency, brief, types):
    spec = types.get(prop.type, {})
    style = 'text'
    if spec.get('formatter') == 'money':
        style, text = 'amount', f'{value:,}' + (f' {currency}' if currency else '')
    elif type(value) is bool:
        text = '是' if value else '否'
    elif type(value) is int and prop.maximum is not None and prop.minimum is not None and prop.maximum > prop.minimum:
        style = 'bar'
        text = f'{value}{prop.unit}' if prop.unit == '%' and prop.maximum == 100 else f'{value}/{prop.maximum}{prop.unit}'
        if not brief:
            filled = round(10 * (value - prop.minimum) / (prop.maximum - prop.minimum))
            labels = {int(n): label for n, label in spec.get('thresholds', {}).items()}
            suffix = next((labels[n] for n in sorted(labels, reverse=True) if n <= value), '')
            text = f"{'█' * filled}{'░' * (10 - filled)} {text} {suffix}".rstrip()
    else:
        text = f"{spec.get('labels', {}).get(value, value)}{prop.unit}"
    if prop.remaining_minutes is not None:
        text += f'（剩余 {prop.remaining_minutes} 分钟）'
    return style, text


def facet_rows(local):
    def row(key, label, value):
        return {'owner': local['actor'], 'key': 'evolution.' + key, 'group': local['facet'],
                'label': label, 'value': str(value), 'style': 'text', 'importance': 'high'}

    if local['name']:
        yield row('position', '地点', local['name'])
    for clock, now in local['clocks'].items():
        yield row('clock', clock, now)
    for i, message in enumerate(local['inbox']):
        yield row(f'inbox.{i}', '收到', message['message'])
    for i, item in enumerate(local['pending']):
        yield row(f'pending.{i}', '待决定', item['reason'] + '（' + '、'.join(item['choices']) + '）')


def panel(state, *, observer=None, brief=False, graph=None):
    who = state['controlled_id'] if observer is None else observer
    local = evolution_view.view(state, who)
    rows = list(facet_rows(local)) if local else []
    if local and local['space'] != 'native':
        return rows
    scope = ObserverContext(state, who)
    remote = _remote_names(scope)
    currency = setting.pinned_world(state).currency
    for prop, name, value in scope.candidates():
        if brief and prop.importance == 'low':
            continue
        style, text = format_value(prop, value, currency, brief, state['definitions']['types'])
        rows.append({'owner': prop.owner, 'key': prop.key, 'group': remote.get(prop.owner, name), 'label': prop.label,
                     'value': text, 'style': style, 'importance': prop.importance})
    priority = get_args(Importance)
    rows.sort(key=lambda row: (priority.index(row['importance']), row['owner'] != scope.me, row['owner'], row['key']))
    if brief:
        return [row for i, row in enumerate(rows) if i < 12 or row['importance'] in ('critical', 'high')]
    return rows
