"""Render one committed node as Markdown. Only prose receives the settlement record."""

import json
import re
from typing import get_args

from domains import evolution_view
import narrative
import projection
import setting
import view_ir as ir
from observation import local_scene
from property_types import Importance
from view_registry import MAX_LOCAL, ViewRegistry, revision


DIVIDER = object()


def blocks_for_turn(state, request):
    """Strictly link this draft's declarations, not inherited presentation data."""
    if not request.view_widgets and not narrative.custom_names(request.narration):
        return {}
    if request.view_widgets and len(state['view_widgets']) > MAX_LOCAL:
        raise ValueError('临场控件过多')
    return ViewRegistry({**state, 'view_widgets': request.view_widgets}).blocks


def _inline(value):
    return re.sub(r'([\\`*_\[\]<>|~])', r'\\\1', ' '.join(str(value).splitlines()))


def _quote(value):
    return '\n'.join('> ' + line for line in value.splitlines())


def _join(layout, parts):
    parts = [p for p in parts if p]
    while parts and parts[0] is DIVIDER:
        parts.pop(0)
    while parts and parts[-1] is DIVIDER:
        parts.pop()
    parts = ['---' if part is DIVIDER else part for part in parts]
    if layout == 'ui.Quote':
        return _quote('\n'.join(parts))
    return {'ui.Row': '　', 'ui.Column': '\n\n', 'ui.Lines': '  \n'}[layout].join(parts)


class Markdown:
    def __init__(self, state, graph, body):
        self.registry = ViewRegistry.for_display(state)
        self.me = 'character:' + state['controlled_id']
        self.actors, self.names, self.fields = projection.turn_projection(state, graph)
        self.currency = setting.pinned_world(state).currency
        self.world = state['world'].copy()
        if local_scene(state['characters'][state['controlled_id']]) is None:
            self.world['location'] = None
        self.prose = lambda style: narrative.render(state, style) if body else ''
        self.bound = set()

    def _value(self, prop, value, renderer):
        custom = self.registry.renderers.get(renderer)
        if custom:
            renderer = custom.base
        if not renderer:
            spec = self.registry.types['types'].get(prop.type, {})
            kind = spec.get('type')
            if 'std.Percentage' in self.registry.lineage(prop.type):
                renderer = 'ui.Percentage'
            elif kind in ('Bounded', 'Resource'):
                renderer = 'ui.Progress'
            elif kind == 'Enum':
                renderer = 'ui.Badge'
        if renderer == 'ui.Progress':
            lo, hi = prop.minimum, prop.maximum
            width, full, empty = (custom.width, custom.filled, custom.empty) if custom else (10, '█', '░')
            n = round(width * (value - lo) / (hi - lo)) if hi > lo else 0
            text = f'`{full * n}{empty * (width - n)}` {value}/{hi}{_inline(prop.unit)}'
        elif renderer == 'ui.Percentage':
            text = f'{value}%'
        elif renderer == 'ui.Money':
            text = f'{value:,}' + (f' {_inline(self.currency)}' if self.currency else '')
        else:
            _, text = projection.format_value(prop, value, self.currency, True, self.registry.types['types'])
            return f'`{text.replace("`", "ˋ")}`' if renderer == 'ui.Badge' else _inline(text)
        if prop.remaining_minutes is not None:
            text += f'（剩余 {prop.remaining_minutes} 分钟）'
        return text

    def binding(self, node, owner):
        key = owner, node.field
        self.bound.add(key)
        if node.fallback:
            self.bound.add((owner, node.fallback))
            if key not in self.fields:
                key = owner, node.fallback
        if key not in self.fields:
            return ''
        prop, value = self.fields[key]
        if node.below is not None and value >= node.below:
            return ''
        label = prop.label if node.label is True else node.label
        text = (_inline(label) + '：' if label else '') + self._value(prop, value, node.renderer)
        renderer = self.registry.renderers.get(node.renderer)
        return _quote(text) if (renderer.base if renderer else node.renderer) == 'ui.Quote' else text

    def effects(self, node):
        priority = get_args(Importance)
        rows = []
        for key, (prop, value) in self.fields.items():
            if key in self.bound or prop.importance not in node.importance:
                continue
            owner = '' if prop.owner == self.me else _inline(self.names[prop.owner]) + ' · '
            _, text = projection.format_value(prop, value, self.currency, True, self.registry.types['types'])
            rows.append((priority.index(prop.importance), key, f'{owner}{_inline(prop.label)}：{_inline(text)}'))
        return _quote('  \n'.join(row[-1] for row in sorted(rows)[:node.limit]))

    def element(self, node, owner):
        if isinstance(node, ir.Binding):
            return self.binding(node, owner)
        if isinstance(node, ir.Name):
            return f'**{_inline(node.title or self.names[owner])}**'
        if isinstance(node, ir.Header):
            values = {**self.world, 'day': f"第 {self.world['day']} 天"}
            if values.get('weekday'):
                values['weekday'] = '星期' + values['weekday']
            parts = [_inline(x) for x in [node.title, *(values.get(k) for k in node.fields)] if x]
            return '　·　'.join([f'**{parts[0]}**', *parts[1:]]) if parts else ''
        if isinstance(node, ir.Narration):
            return self.prose(node.style)
        if isinstance(node, ir.Divider):
            return DIVIDER
        if isinstance(node, ir.Slot):
            return _join('ui.Lines', [self.binding(child, self.me) for _, widget in sorted(self.registry.local.items())
                                      if widget.slot == node.slot for child in widget.children])
        if isinstance(node, ir.Effects):
            return self.effects(node)
        widget = self.registry.widgets[node.widget]
        if node.repeat:
            return _join('ui.Column', [self.widget(widget, actor) for actor in self.actors if actor != self.me])
        return self.widget(widget, owner)

    def widget(self, widget, owner):
        return _join(widget.layout, [self.element(child, owner) for child in widget.children])


def render_turn(state, simulation_report, *, body=True):
    local = evolution_view.view(state, state['controlled_id'])
    if local and (local['space'] != 'native' or evolution_view.report(state, local).get('switch')):
        return render(state, body=body)
    notices = []
    interrupted = simulation_report.get('status') == 'interrupted'
    if interrupted:
        notices.append(f"interrupted {simulation_report['actual_end_time']} {simulation_report['reason']}")
    director = simulation_report.get('director', {})
    if director.get('requests'):
        # AgentExchange exposes pending jobs on dry runs; commit defers the unanswered ones.
        director = director.copy()
        director['deferred'] = [job['candidate']['candidate_id'] for job in director.pop('requests')]
    if director.get('deferred') or director.get('discarded'):
        notices.append('【导演结算】 ' + json.dumps(director, ensure_ascii=False))
    return '\n'.join([*notices, render(state, body=body and not interrupted)])


def render(state, *, body=True, graph=None):
    local = evolution_view.view(state, state['controlled_id'])
    extra = ''
    if local:
        report = evolution_view.report(state, local)
        body = body and not (report.get('switch') or report.get('interrupted') or report.get('status') == 'interrupted')
        extra = _quote('  \n'.join(f"{_inline(row['label'])}：{_inline(row['value'])}"
                                  for row in projection.facet_rows(local)))
        if local['space'] != 'native':
            # Native widgets, speaker names and payment references are outside this facet.
            turn = state['turn']
            prose = narrative.plain(turn['narration']) if body and (turn.get('advance') or report) else ''
            return _join('ui.Column', [prose, extra])
    renderer = Markdown(state, graph, body)
    text = renderer.widget(renderer.registry.turn, renderer.me)
    if extra:
        text = _join('ui.Column', [text, extra])
    return '【创世模式】\n' + text if state.get('author', {}).get('mode') else text
