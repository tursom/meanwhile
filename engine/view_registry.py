"""Link story layouts to the current node's type registry without accessing instance values."""

from graphlib import TopologicalSorter

from pydantic import TypeAdapter

import setting
import view_ir as ir
from type_system.expressions import unwrap_optional
from type_system.registry import Qualified, digest


BUILTINS = {'ui.Text', 'ui.Money', 'ui.Progress', 'ui.Badge', 'ui.Quote', 'ui.Percentage'}
MAX_LOCAL = 32
LOCAL = TypeAdapter(dict[Qualified, ir.LocalWidget])


def revision(config):
    try:
        packages = setting.view_packages(config)
    except (OSError, ValueError) as exc:
        # Version and context tokens must still work while the layout is unavailable.
        return digest({'unavailable': str(exc)})
    return digest([package.model_dump() for package in packages])


def _check(condition, message):
    if not condition:
        raise ValueError(message)


class ViewRegistry:
    @classmethod
    def for_display(cls, state):
        """Never reuse a partially linked registry or retry a broken package in fallback."""
        try:
            return cls(state)
        except (OSError, ValueError) as exc:
            return cls(state, _fallback=str(exc))

    def __init__(self, state, *, config=None, _fallback=None):
        self.fallback = _fallback
        self.types = state['definitions']
        self.widgets, self.renderers, self.blocks, self.entries = {}, {}, {}, {}
        self.slots = set()
        defaults = ir.DEFAULT.model_copy(deep=True)
        person = defaults.widgets['ui.Person']
        bound = self.types['structs']['core.Character'].get('properties', {})
        person.children = [child for child in person.children if not isinstance(child, ir.Binding) or child.field in bound]
        self._install('ui', defaults)
        self.turn = defaults.turn
        if self.fallback is None:
            self._install_live(config or setting.pinned_story(state), state)
        self._register('ui.Turn', 'turn', self.turn)
        self._link()
        self.local = {}
        if self.fallback is None:
            self._install_local(state['view_widgets'])

    def _install_live(self, story, state):
        world = setting.pinned_world(state) if 'world_id' in state else setting.world(story.world)
        packages = {p.id: p for p in setting.view_packages(story, state.get('resources', {}).get('catalog'))}
        for package in packages.values():
            _check(package.id not in ('world', 'story', 'local', 'ui', 'narrative'), '视图包命名空间保留')
            for name, version in package.requires.items():
                _check(name in packages and packages[name].version == version, f'视图包依赖不符：{name} {version}')
            for name, version in package.requires_types.items():
                installed = self.types['stdlib'].get(name) or self.types['modules'].get(name, {}).get('version')
                _check(installed == version, f'类型包依赖不符：{name} {version}')
        order = TopologicalSorter({name: sorted(p.requires) for name, p in sorted(packages.items())})
        for name in order.static_order():
            self._install(name, packages[name].definitions, packages[name])
        self._install('world', world.views)
        self._install('story', story.views)
        self.turn = story.views.turn or world.views.turn or self.turn

    def _install_local(self, widgets):
        self.local = LOCAL.validate_python(widgets, strict=True)
        _check(len(self.local) <= MAX_LOCAL, '临场控件过多')
        for key, widget in self.local.items():
            _check(key.startswith('local.') and widget.slot in self.slots, f'临场视图命名空间或插槽无效：{key} ({widget.slot})')
            self._register(key, 'local', widget)
            for binding in widget.children:
                _check(binding.field.rpartition('.')[0] in self.types['components'] and not binding.fallback
                       and binding.renderer in BUILTINS | {None},
                       '临场控件只能绑定组件字段并使用内置渲染器')
                self._binding(key, binding)
            self.entries['ui.Turn']['dependencies'].add(key)

    def _register(self, key, kind, obj):
        _check(key not in self.entries, f'视图重复定义：{key}')
        self.entries[key] = {'kind': kind, 'definition': obj.model_dump(exclude_defaults=True), 'dependencies': set()}

    def _install(self, namespace, library, package=None):
        for group in ('renderers', 'widgets', 'blocks'):
            target = getattr(self, group)
            for key, obj in getattr(library, group).items():
                _check(key.startswith(namespace + '.'), f'视图命名空间错误：{key}')
                if group == 'blocks':
                    _check(key not in self.entries, f'视图重复定义：{key}')
                    self.entries[key] = {'kind': 'block', 'definition': obj, 'dependencies': set()}
                else:
                    self._register(key, group[:-1], obj)
                target[key] = obj
                if package:
                    for ref in self._references(obj):
                        prefix = ref.partition('.')[0]
                        _check(prefix in {namespace, 'ui'} or prefix in package.requires,
                               f'未声明视图包依赖：{prefix}')
                    refs = [obj.accepts] if group == 'renderers' else [
                        path for child in getattr(obj, 'children', ()) if isinstance(child, ir.Binding)
                        for path in (child.field, child.fallback) if path]
                    for ref in refs:
                        prefix = ref.partition('.')[0]
                        if prefix in self.types['modules']:
                            _check(prefix in package.requires_types, f'未声明类型包依赖：{prefix}')

    @staticmethod
    def _references(obj):
        for child in getattr(obj, 'children', ()):
            if isinstance(child, ir.Include):
                yield child.widget
            elif isinstance(child, ir.Binding) and child.renderer:
                yield child.renderer

    def _field_type(self, path):
        parent, _, alias = path.rpartition('.')
        if parent in self.types['components']:
            prop = self.types['components'][parent]['properties'].get(alias)
            _check(prop, f'未定义组件字段：{path}')
            return self.types['properties'][prop]['type']
        kind = 'core.Character'
        for field in path.split('.')[:-1]:
            spec = self.types['structs'].get(kind, {})
            kind = spec.get('fields', {}).get(field)
            _check(kind, f'未定义人物字段：{path}')
            kind = unwrap_optional(kind)
        prop = self.types['structs'].get(kind, {}).get('properties', {}).get(alias)
        _check(prop, f'未绑定人物属性：{path}')
        return self.types['properties'][prop]['type']

    def _check_renderer(self, kind, renderer):
        spec = self.types['types'].get(kind)
        _check(spec, f'未注册值类型：{kind}')
        if renderer == 'ui.Progress':
            _check(spec['type'] in ('Bounded', 'Resource') or (spec['type'] == 'Integer' and
                   spec.get('min') is not None and spec.get('max') is not None), f'{kind} 不支持进度条')
        elif renderer in ('ui.Money', 'ui.Percentage'):
            _check(renderer.replace('ui.', 'std.') in self.lineage(kind), f'{kind} 不能使用 {renderer}')

    def lineage(self, kind):
        while kind:
            yield kind
            kind = self.types['types'].get(kind, {}).get('base')

    def _binding(self, key, child):
        kind = self._field_type(child.field)
        if child.fallback:
            _check(self._field_type(child.fallback) == kind, '回退属性类型必须相同')
        deps = self.entries[key]['dependencies']
        deps.add(kind)
        if child.below is not None:
            _check(self.types['types'][kind]['type'] in ('Integer', 'Bounded', 'Resource'), 'below 只支持整数或资源')
        renderer = child.renderer
        if renderer:
            deps.add(renderer)
            if renderer in BUILTINS:
                self._check_renderer(kind, renderer)
            else:
                _check(renderer in self.renderers and self.renderers[renderer].accepts in self.lineage(kind),
                       f'未注册或类型不符的渲染器：{renderer}')

    def _link(self):
        for key, renderer in self.renderers.items():
            self._check_renderer(renderer.accepts, renderer.base)
            self.entries[key]['dependencies'].update((renderer.accepts, renderer.base))
        graph = {}
        for key, widget in {**self.widgets, 'ui.Turn': self.turn}.items():
            graph[key] = []
            deps = self.entries[key]['dependencies']
            for child in widget.children:
                if isinstance(child, ir.Include):
                    _check(child.widget in self.widgets, f'未知控件或无效控件参数：{child.widget}')
                    graph[key].append(child.widget)
                    deps.add(child.widget)
                elif isinstance(child, ir.Binding):
                    self._binding(key, child)
                elif isinstance(child, ir.Slot):
                    _check(key == 'ui.Turn' and child.slot not in self.slots, '插槽只能在回合根声明一次')
                    self.slots.add(child.slot)
                else:
                    deps.add(child.widget)
        # Compute expansion costs bottom up; never recursively expand an unchecked DAG.
        size, count, repeated, depth = {}, {}, {}, {}
        for key in TopologicalSorter(graph).static_order():
            children = (self.turn if key == 'ui.Turn' else self.widgets[key]).children
            size[key] = len(children) + sum(size[name] for name in graph[key])
            depth[key] = 1 + max((depth[name] for name in graph[key]), default=0)
            _check(size[key] <= 256 and depth[key] <= 16, '视图展开过大或嵌套过深')
            count[key] = sum(isinstance(c, ir.Narration) for c in children) + sum(count[n] for n in graph[key])
            repeated[key] = any(repeated[n] for n in graph[key])
            for child in children:
                if isinstance(child, ir.Include) and child.repeat:
                    _check(not count[child.widget] and not repeated[child.widget], '不能重复正文或嵌套重复')
                    repeated[key] = True
        _check(count['ui.Turn'] == 1, '回合视图必须恰好包含一个正文控件')

    def inspect(self, query, key=None):
        entries = {k: {**v, 'dependencies': sorted(v['dependencies'])} for k, v in self.entries.items()}
        result = {'digest': digest(entries)}
        if self.fallback is not None:
            result.update(fallback=True, diagnostics=[self.fallback])
        if query == 'list':
            return {**result, 'entries': {k: v['kind'] for k, v in sorted(entries.items())}}
        if query == 'usages':
            return {**result, 'id': key, 'usages': sorted(k for k, v in entries.items() if key in v['dependencies'])}
        _check(key in entries, f'未知视图：{key}')
        data = entries[key]
        return {**result, 'id': key, **(data if query == 'describe' else {query: data[query]})}
