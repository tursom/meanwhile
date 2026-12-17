"""Read-only projections of one native node's logical facts and private records."""

from bisect import bisect_left, bisect_right
from copy import copy, deepcopy
from functools import cached_property
from heapq import merge
from itertools import islice

from contracts import for_registry
from observation import position
import rewrite_index
from runtime import game
import scenes
import setting
from state import require, _validated
from type_modules import digest
from worldgraph import EDGES, WorldGraph


GROUPS = ('characters', 'scenes', 'items', 'relationships', 'visitors', 'passages')
COLD = {*GROUPS, 'pending', 'graph', 'rulesets', 'definitions', 'view_widgets', 'rewrites'}
RESOURCE_CATALOG = 'resources/catalog'
_INDEXES = ('@who', '@door', '@rel', '@item', '@content', '@rewrite')


class _OverlayReader:
    """Adapt root-qualified Overlay reads to a single, already selected node."""

    def __init__(self, view):
        self.view = view

    def get(self, root, key):
        require(root == self.view.root, '读取节点不一致')
        return self.view.get(key)

    def items(self, root, prefix, reverse=False):
        require(root == self.view.root, '读取节点不一致')
        return self.view.items(prefix, reverse)


class View:
    """Borrow immutable native inputs. Return detached JSON, never writable handles."""

    def __init__(self, state, private):
        self._state = state
        self._private = private
        self._groups = {name: state[name] for name in GROUPS}
        self._groups.update({f'graph/{name}': rows for name, rows in state['graph'].items() if isinstance(rows, dict)})
        self._single = {k: state[k] for k in ('definitions', 'rewrites', 'view_widgets', 'rulesets')}
        if 'catalog' in state.get('resources', {}):
            self._single[RESOURCE_CATALOG] = state['resources']['catalog']
        self._indexes = {}
        self._keys = {}
        self.root = None  # timeline.reader attaches the native node identity.
        self.now = state['world']['elapsed_minutes']
        require(private.get(game.MANIFEST) in game.READABLE_FORMATS, '作用域清单无效')
        if private.get(game.MANIFEST) in game.retained.FORMATS:
            game.retained.check_policy(private)

    @property
    def store(self):
        return _OverlayReader(self)

    @cached_property
    def hot(self):
        state = self._state
        fields = deepcopy({k: v for k, v in state.items() if k not in COLD})
        fields['$serial'] = self._private['$serial']
        fields['$custom'] = any(v for k, v in state['graph'].items() if k != 'events')
        fields['$types'] = digest(state['definitions'])
        if state['rulesets']:
            fields['$rulesets'] = True
        if self._private.get('$simulation'):
            fields['$simulation'] = True
        return fields

    @cached_property
    def definitions(self):
        return deepcopy(self._state['definitions'])

    @cached_property
    def rules(self):
        return for_registry(self.definitions)

    def _index(self, name):
        """Build only the requested family. Index entries are IDs, not permissions."""
        if name not in self._indexes:
            state = self._state
            if name == '@who':
                rows = {f'@who/{room}/{who}': who for who, person in state['characters'].items()
                        if (room := position(person)) is not None}
            elif name == '@door':
                rows = {f'@door/{edge[side]}/{key}': key for key, edge in state['passages'].items()
                        for side in ('a', 'b')}
            elif name == '@rel':
                rows = {f"@rel/{key.partition('->')[0]}/{key}": key for key in state['relationships']}
            elif name in ('@item', '@content'):
                # A carrier without a position still owns a whole placement tree.
                items, contents = {}, {}
                for key, room in scenes.item_rooms(state).items():
                    if room is not None:
                        items[f'@item/{room}/{key}'] = key
                    elif loc := state['items'][key]['location']:
                        contents[f"@content/{loc['target']}/{key}"] = key
                self._indexes.update({'@item': items, '@content': contents})
                return self._indexes[name]
            else:
                rows = dict(rewrite_index.indexes(state))
            self._indexes[name] = rows
        return self._indexes[name]

    def get(self, key):
        group, _, entry = key.rpartition('/')
        if group in self._groups:
            value = self._groups[group].get(entry)
        elif key in self._single:
            value = self._single[key]
        elif (name := key.partition('/')[0]) in _INDEXES:
            value = self._index(name).get(key)
        else:
            value = self._private.get(key)
        return deepcopy(value)

    def _paths(self, name, prefix, reverse):
        if name not in self._keys:
            if name in self._groups:
                paths = (f'{name}/{key}' for key in self._groups[name])
            elif name in _INDEXES:
                paths = self._index(name)
            else:
                paths = (*self._private, *self._single)
            self._keys[name] = sorted(paths)
        keys = self._keys[name]
        start = bisect_left(keys, prefix)
        stop = bisect_right(keys, prefix, lo=start, key=lambda path: path[:len(prefix)])
        indices = range(start, stop)
        for i in reversed(indices) if reverse else indices:
            yield keys[i]

    def items(self, prefix, reverse=False):
        """Stable prefix order, including reverse actor history and numeric due keys."""
        # Qualified lookups need just one index. Short prefixes can span families.
        names = (*self._groups, *_INDEXES)
        for name in names:
            if prefix.startswith(name + '/'):
                for key in self._paths(name, prefix, reverse):
                    yield key, self.get(key)
                return
        streams = [self._paths(None, prefix, reverse)]
        streams.extend(self._paths(name, prefix, reverse) for name in names if name.startswith(prefix))
        for key in merge(*streams, reverse=reverse):
            yield key, self.get(key)

    def scan_prefix(self, prefix):
        return self.items(prefix)

    def prefetch(self, keys):
        if hasattr(self._private, 'prefetch'):
            self._private.prefetch(keys)

    def activities(self):
        return deepcopy(self._state['graph'].get('activities', {}))

    def full(self):
        return deepcopy(self._state)

    def parts(self, parent_ref):
        return rewrite_index.parts(self, parent_ref)

    def memories(self, who, limit=10):
        return game.memories(self, who, limit)

    def _matter_frames(self, who):
        """Trusted query on this node only, not part of a player's draft or prompt."""
        from domains import evolution_view, recognition, retained

        require(self.get(game.MANIFEST) == retained.MATTERS_FORMAT and isinstance(who, str)
                and who in self._state['characters']
                and self.now == self._state['world']['elapsed_minutes'], '需要当前节点的本人事项视图')
        facet = evolution_view.view(self._state, who)
        require(not facet or facet['space'] == 'native', '当前形态不可查询原生事项')
        visible = recognition.marks(self._state, who)
        return retained.matter_frames(self, game._root(self.hot, who), visible, self._state, who)

    def delivery_candidates(self, who):
        from runtime import candidates
        return candidates.eligible(game.retained.MATTER_CHOICES, self._matter_frames(who),
                                   complete=True, kind='consider_delivery')

    def behavior_candidates(self, who, *, limit=1):
        """Compete over authorized local proposals without selecting an action target."""
        from runtime import candidates
        return candidates.select(game.retained.MATTER_CHOICES, self._matter_frames(who), complete=True, limit=limit)

    def cognition(self, who, limit=10, *, state=None, topic_filter=()):
        from domains import recognition, retained

        # Only one forecast per actor and instant; never share it with a later query.
        query = copy(self)
        query._retained_query = {}
        current = self._state if state is None else state
        recent = set()
        records = game.memories(query, who, limit, selected=recent)
        result = {'scope': {'actor': who, 'generation': self.hot['generations']['character:' + who]},
                  'memories': records}
        if policy := recognition.policy(current):
            people, features = recognition.visible(current, who, policy.surroundings)
            features['visual/1'] = people.values()
            result.update(game.relevant(query, who, features, recent, topic_filter=topic_filter))
            manifest = self.get(game.MANIFEST)
            if manifest in retained.FORMATS:
                root = game._root(self.hot, who)
                result['impressions'] = retained.impressions(query, root, people.values())
                if manifest == retained.MATTERS_FORMAT:
                    result['matters'] = retained.matters(self, root, people.values())
        return result

    def _add(self, state, group, key):
        if key not in state[group]:
            obj = self.get(f'{group}/{key}')
            require(obj is not None, f'实体不存在：{group}/{key}')
            state[group][key] = obj
        return state[group][key]

    def _rooms(self, state, rooms, radius):
        # Adjacent rooms contribute environment/doors only, not their contents.
        seen, frontier = set(), set(rooms)
        for depth in range(radius + 1):
            if not frontier:
                break
            seen.update(frontier)
            following = set()
            for key in sorted(frontier):
                self._add(state, 'scenes', key)
                if depth < radius:
                    for _, edge in self.items(f'@door/{key}/'):
                        passage = self._add(state, 'passages', edge)
                        following.update((passage['a'], passage['b']))
            frontier = following - seen
        for room in list(state['scenes'].values()):
            parent = room['parent']
            while parent and parent not in state['scenes']:
                parent = self._add(state, 'scenes', parent)['parent']

    def _people(self, state, required, rooms):
        # Context renders each loaded observer separately. Close over their sensors
        # and co-occupants, without treating a sensor room as its owner's position.
        people = state['characters']
        pending_rooms = rooms.copy()
        while required or pending_rooms:
            for room in sorted(pending_rooms):
                required.update(who for _, who in self.items(f'@who/{room}/'))
                for _, item in self.items(f'@item/{room}/'):
                    self._add(state, 'items', item)
            pending_rooms.clear()
            sources = set()
            for who in sorted(required - people.keys()):
                person = self._add(state, 'characters', who)
                visit = self.get('visitors/' + who)
                if visit:
                    state['visitors'][who] = visit
                if (room := position(person)) is not None:
                    if room not in rooms:
                        pending_rooms.add(room)
                        rooms.add(room)
                elif person.get('inventory'):
                    pending = list(person['inventory'])
                    while pending:
                        item = pending.pop()
                        if item not in state['items']:
                            self._add(state, 'items', item)
                            pending.extend(child for _, child in self.items(f'@content/{item}/'))
                sources.update(person.get('observation_sources', ()))
            required = sources
        for who in people:
            for _, pair in self.items(f'@rel/{who}/'):
                if pair.split('->')[1] in people:
                    self._add(state, 'relationships', pair)

    def _rule_scope(self, state, required, rooms):
        # Custom-only projections can be evaluated from their explicit endpoints.
        # Native edges may traverse implicit neighbours outside this slice.
        graph = state['graph']
        for group in graph:
            if group != 'events':
                graph[group] = deepcopy(self._state['graph'][group])
        refs = set()
        for rule in graph['rules'].values():
            spec = graph['projections'].get(rule['projection'])
            require(spec and not (EDGES & set(spec['edges'])), '投影需要完整拓扑')
            refs.add(rule['source'])
        for edge in graph['edges'].values():
            refs.update((edge['source'], edge['target']))
        for ref in refs:
            kind, key = ref.split(':', 1)
            if kind == 'character':
                required.add(key)
            elif kind == 'scene':
                rooms.add(key)
            elif kind != 'node':
                raise ValueError('关系依赖场外实体')

    def _slice(self, observer, context):
        facts = self._state
        state = deepcopy({k: v for k, v in facts.items() if k not in (*GROUPS, 'pending', 'graph')})
        state.update({group: {} for group in GROUPS})
        state['graph'] = {group: {} for group in facts['graph']}
        if context and self.get(game.MANIFEST) in game.PAGED_FORMATS:
            # @due sorts by numeric due time, breaking ties in queue order.
            state['pending'] = deepcopy(sorted(facts['pending'], key=lambda task: task['due'])[:8])
        else:
            state['pending'] = [task for _, task in islice(self.items('@due/'), 8)] if context else []
        library = state['rewrites']
        require(not library['constraints'], '约束需要完整拓扑')
        config = setting.pinned_story(state)
        required = {config.initial_control, state['controlled_id']}
        for owner in state['components']:
            if owner.startswith('relationship:'):
                required.update(owner.split(':', 1)[1].split('->'))
            elif owner.startswith('scene:'):
                # A component timer needs its owner, not the room's occupants or items.
                self._add(state, 'scenes', owner.split(':', 1)[1])
        if observer:
            required.add(observer)
        rooms = set()
        indexed = (
            any(library[group] for group in ('quantities', 'ledgers', 'scheduled', 'projections'))
            or any(spec.get('require') or any('transfer' in effect for effect in spec.get('effects', ()))
                   for name, spec in library['transforms'].items()
                   if name != 'speech.Say' or spec.get('effects'))
            or any(spec.get('role') == 'part' for spec in state['definitions']['nodes'].values())
        )
        if indexed:
            require(not state['rulesets'] and not facts['graph']['rules'], '全局规则需要完整拓扑')
        elif self.hot['$custom']:
            self._rule_scope(state, required, rooms)
        self._people(state, required, rooms)
        state['components'] = {k: v for k, v in state['components'].items()
                               if not k.startswith('character:') or k[10:] in state['characters']}
        # Recorded tasks contain SceneRefs but don't activate the entire room.
        for task in [*state['turn']['schedule'], *(event['task'] for event in state['pending'])]:
            self._add(state, 'scenes', task['scene'])
        self._rooms(state, rooms, 8)
        if indexed:
            rewrite_index.Scope(self, state).load(rooms)
        return _validated(state, local=True)

    def window(self, observer=None, *, context=False):
        if self._state.get('evolution') or 'author' in self._state:
            return self.full()
        try:
            state = self._slice(observer, context)
            if self.hot['$custom']:
                WorldGraph._from_validated(state)
            return state
        except ValueError:
            # Cross-window references need the complete topology. Visibility is
            # still decided independently for each observer by the renderer.
            return self.full()

    def preview(self, turn, observer=None):
        # Execute once against a complete, detached graph. The caller projects
        # the result for the requested observer, using the original private scope.
        after = WorldGraph(self.full()).commit(turn, count_turn=False)._facts
        game.check_linked_events(self, after)
        game.rehearsal(self, after)
        return after
