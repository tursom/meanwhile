"""Snapshot partitioning. A hot frame points at a persistent, slot-local object map."""
from copy import deepcopy
from functools import cached_property
from itertools import islice

import cas
from runtime import game
from domains.lifecycle import Clock
from domains import property_lifecycle
import rewrite_index
import scenes
import setting
from observation import position
from type_modules import digest
from contracts import for_registry
from state import normalize, require, _validated
from worldgraph import EDGES, GraphData, WorldGraph


GROUPS = ('characters', 'scenes', 'items', 'relationships', 'visitors', 'passages')
COLD = {*GROUPS, 'pending', 'graph', 'rulesets', 'definitions', 'view_widgets', 'rewrites'}
ROOT = '$blocks'
RESOURCE_CATALOG = 'resources/catalog'


def _records(state, dirty=None):
    """Encode only the simulation slice supplied by the caller, including its indexes."""
    occupied = {position(person) for person in state['characters'].values()} - {None}
    records = {'definitions': state['definitions'], 'rewrites': state['rewrites']}
    if 'catalog' in state.get('resources', {}):
        # CAS treats None as deletion; even a JSON null must round-trip.
        records[RESOURCE_CATALOG] = [state['resources']['catalog']]
    if state['view_widgets']:
        records['view_widgets'] = state['view_widgets']
    if state['rulesets']:
        records['rulesets'] = state['rulesets']
    for group in GROUPS:
        for key, raw in state[group].items():
            if dirty is not None and (group, key) not in dirty:
                continue
            value = property_lifecycle.encode(state, f'{group}/{key}', deepcopy(raw))
            if group == 'characters':
                records['profile/' + key] = value.pop('profile')
                if (room := position(value)) is not None:
                    records[f'@who/{room}/{key}'] = key
            elif group == 'scenes' and key in occupied:
                value['last_updated'] = 0  # Derived from the hot clock while occupied.
            elif group == 'passages':
                for side in ('a', 'b'):
                    records[f'@door/{value[side]}/{key}'] = key
            elif group == 'relationships':
                source, _ = key.split('->')
                records[f'@rel/{source}/{key}'] = key
            records[f'{group}/{key}'] = value
    for key, room in scenes.item_rooms(state).items():
        if room is not None:
            records[f'@item/{room}/{key}'] = key
        elif loc := state['items'][key]['location']:
            # A carrier without a room still owns a whole placement tree.
            records[f"@content/{loc['target']}/{key}"] = key
    for group, entries in state['graph'].items():
        if group != 'events':
            for key, entry in entries.items():
                if dirty is not None and ('graph', group, key) not in dirty:
                    continue
                path = f'graph/{group}/{key}'
                records[path] = property_lifecycle.encode(state, path, entry.copy())
    records.update(rewrite_index.indexes(state, dirty))
    return records


def _queue_key(due, seq):
    # Decimal length keeps the ordering valid even for very large time jumps.
    return f'@due/{len(str(due)):05}/{due}/{seq:020}'


def _put_event(edits, state, key, seq, event, previous=None):
    edits['events/' + key] = [seq, event]
    edits[f'@order/{seq:020}'] = key
    game.capture(edits, state, key, seq, event, previous=previous)


def _hot(state, root, serial, custom):
    tracking = state['tracking']
    hot_expiry = {k: v for k, v in tracking['expiry'].items() if k.partition('/')[0] not in COLD}
    fields = {k: v for k, v in state.items() if k not in COLD}
    if 'catalog' in state.get('resources', {}):
        # Keep the key's position, never the frozen definition, in the hot delta.
        fields['resources'] = {**state['resources'], 'catalog': None}
    return {**fields, ROOT: root,
            'tracking': {**tracking, 'expiry': hot_expiry},
            **({'$rulesets': True} if state['rulesets'] else {}),
            **({'$simulation': True} if any(p.get('causal') for p in state['rewrites']['projections'].values()) else {}),
            '$serial': serial, '$custom': custom, '$types': digest(state['definitions'])}


def _custom(state):
    return any(group != 'events' and entries for group, entries in state['graph'].items())


def pack(db, state):
    edits = _records(state)
    edits[game.MANIFEST] = game.FORMAT
    serial = 0
    for key, event in state['graph']['events'].items():
        _put_event(edits, state, key, serial, event)
        serial += 1
    for task in state['pending']:
        edits[_queue_key(task['due'], serial)] = task
        serial += 1
    return _hot(state, cas.Store(db).update('', edits), serial, _custom(state))


class View:
    """Short-lived reader for one immutable timeline root under the caller's DB lock."""

    def __init__(self, db, hot):
        self.hot = hot
        self.store = cas.Store(db)
        self.root = hot[ROOT]
        require(self.get(game.MANIFEST) == game.FORMAT, '作用域清单无效或尚未离线迁移')
        self.now = hot['world']['elapsed_minutes']

    def get(self, key):
        return self.store.get(self.root, key)

    def items(self, prefix, reverse=False):
        return self.store.items(self.root, prefix, reverse=reverse)

    @cached_property
    def definitions(self):
        definitions = self.get('definitions')
        require(definitions is not None and self.hot['$types'] == digest(definitions), '类型注册表摘要不一致')
        return definitions

    @cached_property
    def rules(self):
        return for_registry(self.definitions)

    def _empty(self):
        state = {**{k: deepcopy(v) if k in ('tracking', 'world', 'components', 'timers', 'generations') else v
                   for k, v in self.hot.items() if not k.startswith('$')},
                'definitions': self.definitions,
                'rewrites': self.get('rewrites'),
                'view_widgets': self.get('view_widgets') or {},
                'rulesets': self.get('rulesets') if self.hot.get('$rulesets') else [],
                **{group: {} for group in GROUPS}, 'pending': [], 'graph': GraphData().model_dump()}
        if 'catalog' in state.get('resources', {}):
            record = self.get(RESOURCE_CATALOG)
            require(isinstance(record, list) and len(record) == 1, '资源目录区块无效或缺失')
            state['resources'] = {**state['resources'], 'catalog': record[0]}
        return state

    def _add(self, state, group, key, obj=None):
        if key in state[group]:
            return state[group][key]
        obj = self.get(f'{group}/{key}') if obj is None else obj
        require(obj is not None, f'区块不存在：{group}/{key}')
        property_lifecycle.decode_record(state, f'{group}/{key}', obj)
        if group == 'characters':
            obj['profile'] = self.get('profile/' + key)
            require(obj['profile'] is not None, '人物档案缺失')
        state[group][key] = obj
        return obj

    def _graph(self, state):
        for path, obj in self.items('graph/'):
            _, group, key = path.split('/', 2)
            state['graph'][group][key] = property_lifecycle.decode_record(state, path, obj)

    def full(self):
        state = self._empty()
        for group in GROUPS:
            for path, obj in self.items(group + '/'):
                self._add(state, group, path.split('/', 1)[1], obj)
        self._graph(state)
        for _, key in self.items('@order/'):
            state['graph']['events'][key] = self.get('events/' + key)[1]
        state['pending'] = [task for _, task in self.items('@due/')]
        self._occupied(state)
        property_lifecycle.decode(state)
        return normalize(state)

    def _occupied(self, state):
        # scenes.finish touches every occupied room on each tick. Materialize
        # that clock when the room is loaded instead of writing all remote rooms.
        for person in state['characters'].values():
            if (room := position(person)) is not None:
                state['scenes'][room]['last_updated'] = self.now

    def parts(self, parent_ref):
        return rewrite_index.parts(self, parent_ref)

    def memories(self, who, limit=10):
        return game.memories(self, who, limit)

    def cognition(self, who, limit=10):
        records = self.memories(who, limit)
        return {'scope': {'actor': who, 'generation': self.hot['generations']['character:' + who]},
                'memories': records}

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
        self._graph(state)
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

    def _slice(self, observer=None, request=None, *, context=False, preview=False):
        require('author' not in self.hot, '创世规则和绑定可能跨区，需完整校验')
        state = self._empty()
        library = state['rewrites']
        require(not library['constraints'] and not (request and library['projections']), '约束或结果投影需要完整拓扑')
        if request:
            require(not request.definitions and not request.graph.model_fields_set - {'events', 'property_edits', 'recall'},
                    '图结构编辑需要完整拓扑')
        if request and request.schedule and next(self.items('@due/'), None):
            raise ValueError('登记场景任务需要检查尚未到期的全部时段')
        config = setting.pinned_story(state)
        required = {config.initial_control, state['controlled_id']}
        if state.get('resources'):
            runtime = state['resources']
            require(isinstance(runtime.get('catalog'), dict) and 'bindings' in runtime, '资源目录不完整')
            if request is not None:
                require(not runtime.get('waiting'), '候场结算需要完整名单与房间')
                required.update(actor for actor, systems in runtime['bindings'].items() if systems)
        for owner in state['components']:
            if owner.startswith('character:'):
                if request is not None:
                    required.add(owner.split(':', 1)[1])
            elif owner.startswith('relationship:'):
                required.update(owner.split(':', 1)[1].split('->'))
            elif owner.startswith('scene:'):
                # A component timer needs its owner, not the room's occupants or items.
                self._add(state, 'scenes', owner.split(':', 1)[1])
        if observer:
            required.add(observer)
        rooms = set()
        graph_rewrites = (
            any(library[group] for group in ('constraints', 'quantities', 'ledgers', 'scheduled', 'projections'))
            or any(spec.get('require') or any('transfer' in effect for effect in spec.get('effects', ()))
                   for spec in library['transforms'].values())
        )
        indexed = (graph_rewrites or (request and request.actions) or
                   any(spec.get('role') == 'part' for spec in state['definitions']['nodes'].values()))
        if indexed:
            require(not state['rulesets'] and not next(self.items('graph/rules/'), None), '全局规则需要完整拓扑')
        elif self.hot['$custom']:
            self._rule_scope(state, required, rooms)
        if request:
            edits = request.changes
            for op in request.actions:
                required.update(ref[10:] for ref in op.roles.values() if ref.startswith('character:'))
            if request.minutes and state['rulesets']:
                # Character rules select the cast without requiring the entire event history.
                required.update(config.cast)
                required.update(path.split('/', 1)[1] for path, _ in self.items('visitors/'))
            required.update(edits.get('characters', {}))
            required.update(request.graph.recall)
            for payment in request.payments:
                required.update({getattr(payment, 'from'), payment.to} - {'external'})
            for pair in edits.get('relationships', {}):
                required.update(pair.split('->'))
            required.update(request.routes)
            for route in request.routes.values():
                rooms.update(route)
            rooms.update(edits.get('scenes', {}))
            rooms.update(task.scene for task in request.schedule)
            for key in edits.get('passages', {}):
                door = self._add(state, 'passages', key)
                rooms.update((door['a'], door['b']))
            for _, task in self.items('@due/'):
                if task['due'] > self.now + request.minutes:
                    break
                state['pending'].append(task)
                rooms.add(task['task']['scene'])
            for key in request.graph.events:
                record = self.get('events/' + key)
                if record:
                    state['graph']['events'][key] = record[1]
        self._people(state, required, rooms)
        if request is None:
            state['components'] = {k: v for k, v in state['components'].items()
                                   if not k.startswith('character:') or k[10:] in state['characters']}
        if context:
            state['pending'] = [task for _, task in islice(self.items('@due/'), 8)]
        # Recorded tasks contain SceneRefs but don't activate the entire room.
        for task in [*state['turn']['schedule'], *(event['task'] for event in state['pending'])]:
            self._add(state, 'scenes', task['scene'])
        self._rooms(state, rooms, 1 if request and not preview else 8)
        self._occupied(state)
        if indexed:
            rewrite_index.Scope(self, state).load(request, rooms, display=not request or preview)
        if request:
            for key in request.changes.get('items', {}):
                if key not in state['items']:
                    require(self.get('items/' + key) is None, '物品位于场外')
            # Never write through a partially loaded reference or cross-room index.
            require(request.changes.get('relationships', {}).keys() <= state['relationships'].keys(), '关系跨区')
        property_lifecycle.decode(state)
        return _validated(state, local=True)

    def window(self, observer=None, *, context=False):
        if self.hot.get('evolution'):
            return self.full()
        # Read-only windows don't run GC and may omit off-screen roots.
        try:
            state = self._slice(observer, context=context)
            if self.hot['$custom']:
                # As in commit/preview, graph properties may require off-screen targets.
                WorldGraph._from_validated(state)
            return state
        except ValueError:
            return self.full()

    def _local_turn(self, turn, request, observer=None, *, preview=False):
        before = self._slice(observer, request, preview=preview)
        world = WorldGraph._from_validated(before).commit(turn, local=True, count_turn=not preview)
        # A generated balance edge ID may already belong to an unrelated, unloaded relation.
        for group in ('nodes', 'edges'):
            for key in world._facts['graph'][group].keys() - before['graph'][group].keys():
                require(self.get(f'graph/{group}/{key}') is None, '图实例 ID 冲突')
        return before, world

    def preview(self, turn, observer=None):
        request = self.rules.turn.model_validate(turn)
        if not self.hot.get('evolution') and not self.hot['tracking']['stamps']:
            try:
                _, world = self._local_turn(turn, request, observer, preview=True)
                game.rehearsal(self, world._facts)
                return world._facts
            except ValueError:
                pass
        after = WorldGraph._from_validated(self.full()).commit(turn, count_turn=False)._facts
        game.rehearsal(self, after)
        return after

    def commit(self, turn, *, simulation=None, review=None):
        """Return a validated hot manifest, or None if this turn needs global validation."""
        request = self.rules.turn.model_validate(turn)
        if self.hot.get('evolution') or self.hot['tracking']['stamps'] or request.end_scopes:
            return None  # Off-screen roots and overdue objects require the complete world.
        if self.hot.get('resources', {}).get('building', {}).get('enabled') and (
                not review or simulation or not review.local_candidate() or self.hot['timers'] or
                next(self.items('@due/'), None)):
            return None  # Generation, source and continuity checks need all existing item IDs.
        # Moving a carrier can cancel a future temperature/pose task anywhere.
        if request.routes and next(self.items('@due/'), None):
            return None
        try:
            before, world = self._local_turn(turn, request)
        except ValueError:
            return None
        dirty = set(world.dirty)
        if review:
            review.evaluate(before, world._facts, commit=True)
        # A newly bound timer can bring dormant actors into the working set. Expiry
        # alone is reconstructible from the original block and the new hot clock.
        after = world._facts
        for key, person in before['characters'].items():
            path = 'characters/' + key
            deadlines = before['tracking']['expiry'].get(path)
            if not deadlines or ('characters', key) not in dirty:
                continue
            expected = {'definitions': before['definitions'], 'characters': {key: deepcopy(person)},
                        'tracking': {'expiry': {path: deadlines.copy()}}, 'components': {},
                        'graph': {'nodes': {}, 'edges': {}}, 'world': {},
                        **{group: {} for group in GROUPS if group != 'characters'}}
            property_lifecycle.expire(expected, Clock.read(after))
            if (expected['characters'][key] == after['characters'][key] and
                    expected['tracking']['expiry'].get(path) == after['tracking']['expiry'].get(path)):
                dirty.discard(('characters', key))
        for path in world.dirty:
            if path[0] != 'characters':
                continue
            for state in (before, world._facts):
                if (room := position(state['characters'][path[1]])) is not None:
                    dirty.add(('scenes', room))
        return self.update(before, world._facts, dirty=dirty, simulation=simulation)

    def update(self, before, after, *, dirty=None, simulation=None):
        """Update a closed slice or a complete world, never deleting omitted chunks."""
        local = dirty is not None
        old, new = _records(before, dirty), _records(after, dirty)
        edits = {k: None for k in old.keys() - new.keys()}
        if after['tracking']['turn'] > self.hot['tracking']['turn']:
            edits.update(game.rehearsal(self, after))
        # CAS compares exact JSON bytes for the opaque catalog (True == 1 in Python).
        edits.update({k: v for k, v in new.items() if k == RESOURCE_CATALOG or k not in old or old[k] != v})
        if local and (sizes := rewrite_index.counts_after(self, before, after)):
            edits[rewrite_index.COUNTS] = sizes
        serial = self.hot['$serial']
        prior = before['graph']['events']
        events = after['graph']['events']
        for key in prior:
            if events.get(key) != prior[key]:
                seq = self.get('events/' + key)[0]
                edits['events/' + key] = None
                edits[f'@order/{seq:020}'] = None
                if key in events:
                    _put_event(edits, after, key, seq, events[key], prior[key])
        for key, event in events.items():
            if key not in prior:
                _put_event(edits, after, key, serial, event)
                serial += 1
        if before['pending'] != after['pending']:
            for path, _ in islice(self.items('@due/'), len(before['pending'])):
                edits[path] = None
            for task in after['pending']:
                edits[_queue_key(task['due'], serial)] = task
                serial += 1
        if simulation is not None:
            from director import refresh_watched
            refresh_watched(simulation, edits, after['world']['elapsed_minutes'])
            edits.update(simulation.edits())
        root = self.store.update(self.root, edits)
        return _hot(after, root, serial, self.hot['$custom'] if local else _custom(after))
