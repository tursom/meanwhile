"""Snapshot partitioning. A hot frame points at a persistent, slot-local object map."""
from copy import deepcopy
from itertools import islice

import cas
import scenes
import setting
from type_modules import digest
from contracts import RULES
from state import normalize, require, _validated
from worldgraph import EDGES, GraphData, WorldGraph


GROUPS = ('characters', 'scenes', 'items', 'relationships', 'visitors', 'passages')
COLD = {*GROUPS, 'pending', 'graph', 'rulesets', 'definitions'}
ROOT = '$blocks'


def _time_fields(group, obj, now, pulse, encode):
    # Store deadlines, not a countdown rewritten on every tick. The public contract
    # still presents remaining minutes and one-turn willingness.
    if group == 'characters' and obj.get('intimacy'):
        private = obj['intimacy']
        if private.get('willingness') == 'willing':
            if encode:
                private['$pulse'] = pulse
            elif private.pop('$pulse') != pulse:
                private['willingness'] = None
        _time_fields('intimacy', private, now, pulse, encode)
    for key, entry in list(obj.get('extensions', {}).items()):
        remaining = entry.get('remaining_minutes')
        if remaining is None:
            continue
        if encode:
            entry['remaining_minutes'] += now
        elif remaining > now:
            entry['remaining_minutes'] -= now
        else:
            del obj['extensions'][key]


def _records(state, pulse, dirty=None):
    """Encode only the simulation slice supplied by the caller, including its indexes."""
    now = state['world']['elapsed_minutes']
    occupied = {person['spatial']['scene'] for person in state['characters'].values()}
    records = {'definitions': state['definitions']}
    if state.get('rulesets'):
        records['rulesets'] = state['rulesets']
    for group in GROUPS:
        for key, raw in state[group].items():
            if dirty is not None and (group, key) not in dirty:
                continue
            value = deepcopy(raw)
            _time_fields(group, value, now, pulse, True)
            if group == 'characters':
                records['profile/' + key] = value.pop('profile')
                records[f"@who/{value['spatial']['scene']}/{key}"] = key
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
        records[f'@item/{room}/{key}'] = key
    for group, entries in state['graph'].items():
        if group != 'events':
            for key, entry in entries.items():
                if dirty is not None and ('graph', group, key) not in dirty:
                    continue
                records[f'graph/{group}/{key}'] = entry
    return records


def _event_index(seq, event):
    yield f'@order/{seq:020}'
    for who in event['witnesses'] + event['participants']:
        yield f'@memory/{who}/{seq:020}'


def _queue_key(due, seq):
    # Decimal length keeps the ordering valid even for very large time jumps.
    return f'@due/{len(str(due)):05}/{due}/{seq:020}'


def _put_event(edits, key, seq, event):
    edits['events/' + key] = [seq, event]
    for index in _event_index(seq, event):
        edits[index] = key


def _hot(state, root, pulse, serial, custom):
    return {**{k: v for k, v in state.items() if k not in COLD}, ROOT: root,
            **({'$rulesets': True} if state.get('rulesets') else {}),
            '$pulse': pulse, '$serial': serial, '$custom': custom, '$types': digest(state['definitions'])}


def _custom(state):
    return any(group != 'events' and entries for group, entries in state['graph'].items())


def pack(db, state):
    edits = _records(state, 0)
    serial = 0
    for key, event in state['graph']['events'].items():
        _put_event(edits, key, serial, event)
        serial += 1
    for task in state['pending']:
        edits[_queue_key(task['due'], serial)] = task
        serial += 1
    return _hot(state, cas.Store(db).update('', edits), 0, serial, _custom(state))


class View:
    """Short-lived reader for one immutable timeline root under the caller's DB lock."""

    def __init__(self, db, hot):
        self.hot = hot
        self.store = cas.Store(db)
        self.root = hot[ROOT]
        self.now = hot['world']['elapsed_minutes']
        self.pulse = hot['$pulse']

    def get(self, key):
        return self.store.get(self.root, key)

    def items(self, prefix, reverse=False):
        return self.store.items(self.root, prefix, reverse=reverse)

    def _empty(self):
        definitions = self.get('definitions')
        require(definitions is not None and self.hot['$types'] == digest(definitions), '类型注册表摘要不一致')
        return {**{k: v for k, v in self.hot.items() if not k.startswith('$')},
                'definitions': definitions,
                'rulesets': self.get('rulesets') if self.hot.get('$rulesets') else [],
                **{group: {} for group in GROUPS}, 'pending': [], 'graph': GraphData().model_dump()}

    def _add(self, state, group, key, obj=None):
        if key in state[group]:
            return state[group][key]
        obj = self.get(f'{group}/{key}') if obj is None else obj
        require(obj is not None, f'区块不存在：{group}/{key}')
        _time_fields(group, obj, self.now, self.pulse, False)
        if group == 'characters':
            obj['profile'] = self.get('profile/' + key)
            require(obj['profile'] is not None, '人物档案缺失')
        state[group][key] = obj
        return obj

    def full(self):
        state = self._empty()
        for group in GROUPS:
            for path, obj in self.items(group + '/'):
                self._add(state, group, path.split('/', 1)[1], obj)
        for path, obj in self.items('graph/'):
            _, group, key = path.split('/', 2)
            state['graph'][group][key] = obj
        for _, key in self.items('@order/'):
            state['graph']['events'][key] = self.get('events/' + key)[1]
        state['pending'] = [task for _, task in self.items('@due/')]
        self._occupied(state)
        return normalize(state)

    def _occupied(self, state):
        # scenes.finish touches every occupied room on each tick. Materialize
        # that clock when the room is loaded instead of writing all remote rooms.
        for person in state['characters'].values():
            room = state['scenes'][person['spatial']['scene']]
            room['last_updated'] = self.now

    def memories(self, who, limit=10):
        require(self.get('characters/' + who) is not None and 1 <= limit <= 100, '人物或回忆数量无效')
        records = []
        for _, key in islice(self.items(f'@memory/{who}/', True), limit):
            event = self.get('events/' + key)[1]
            records.append({'event': key, 'role': 'Participated' if who in event['participants'] else 'Witnessed',
                            'summary': event['perspectives'].get(who, event['summary'])})
        return records[::-1]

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

    def _people(self, state, rooms):
        for room in sorted(rooms):
            for _, who in self.items(f'@who/{room}/'):
                self._add(state, 'characters', who)
                visit = self.get('visitors/' + who)
                if visit:
                    state['visitors'][who] = visit
            for _, item in self.items(f'@item/{room}/'):
                self._add(state, 'items', item)
        people = state['characters']
        for who in people:
            for _, pair in self.items(f'@rel/{who}/'):
                if pair.split('->')[1] in people:
                    self._add(state, 'relationships', pair)
        self._occupied(state)

    def _rule_scope(self, state, required, rooms):
        # Custom-only projections can be evaluated from their explicit endpoints.
        # Native edges may traverse implicit neighbours outside this slice.
        graph = state['graph']
        for path, obj in self.items('graph/'):
            _, group, key = path.split('/', 2)
            graph[group][key] = obj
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
        state = self._empty()
        config = setting.story(state['story_id'])
        required = {config.initial_control, state['controlled_id']}
        for owner in state['components']:
            if owner.startswith('character:'):
                required.add(owner.split(':', 1)[1])
            elif owner.startswith('relationship:'):
                required.update(owner.split(':', 1)[1].split('->'))
        if observer:
            required.add(observer)
        rooms = set()
        if self.hot['$custom']:
            self._rule_scope(state, required, rooms)
        if request:
            edits = request.changes
            if request.minutes and state['rulesets']:
                # v1 selects all characters, but does not depend on the complete event history.
                required.update(config.cast)
                required.update(path.split('/', 1)[1] for path, _ in self.items('visitors/'))
            required.update(edits.get('characters', {}))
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
        for who in sorted(required):
            person = self._add(state, 'characters', who)
            rooms.add(person['spatial']['scene'])
        if context:
            state['pending'] = [task for _, task in islice(self.items('@due/'), 8)]
        # Recorded tasks contain SceneRefs but don't activate the entire room.
        for task in [*state['turn']['schedule'], *(event['task'] for event in state['pending'])]:
            self._add(state, 'scenes', task['scene'])
        self._rooms(state, rooms, 1 if request and not preview else 8)
        self._people(state, rooms)
        if request:
            for key in request.changes.get('items', {}):
                if key not in state['items']:
                    require(self.get('items/' + key) is None, '物品位于场外')
            # Never write through a partially loaded reference or cross-room index.
            require(request.changes.get('relationships', {}).keys() <= state['relationships'].keys(), '关系跨区')
        return _validated(state, local=True)

    def window(self, observer=None, *, context=False):
        # Read-only windows don't run GC and may omit off-screen roots.
        try:
            return self._slice(observer, context=context)
        except ValueError:
            # An extension can reference a remote entity. Resolve globally.
            return self.full()

    def preview(self, turn, observer=None):
        request = RULES.turn.model_validate(turn)
        if not self.hot.get('tracking', {}).get('stamps'):
            try:
                before = self._slice(observer, request, preview=True)
                return WorldGraph._from_validated(before).commit(turn, local=True, count_turn=False)._facts
            except ValueError:
                pass
        return WorldGraph._from_validated(self.full()).commit(turn, count_turn=False)._facts

    def commit(self, turn, *, simulation=None):
        """Return a validated hot manifest, or None if this turn needs global validation."""
        request = RULES.turn.model_validate(turn)
        if self.hot.get('tracking', {}).get('stamps') or request.end_scopes:
            return None  # Off-screen roots and overdue objects require the complete world.
        if request.definitions or request.graph.model_fields_set - {'events'}:
            return None
        # Moving a carrier can cancel a future temperature/pose task anywhere.
        if request.routes and next(self.items('@due/'), None):
            return None
        try:
            before = self._slice(request=request)
            world = WorldGraph._from_validated(before).commit(turn, local=True)
        except ValueError:
            return None
        dirty = set(world.dirty)
        for path in world.dirty:
            if path[0] != 'characters':
                continue
            for state in (before, world._facts):
                dirty.add(('scenes', state['characters'][path[1]]['spatial']['scene']))
        return self.update(before, world._facts, dirty=dirty, simulation=simulation)

    def update(self, before, after, *, dirty=None, simulation=None):
        """Update a closed slice or a complete world, never deleting omitted chunks."""
        step = after['turn']
        local = dirty is not None
        pulse = self.pulse + int(local or step['input'] not in ('[切换控制]', '[出场管理]'))
        old, new = _records(before, self.pulse, dirty), _records(after, pulse, dirty)
        edits = {k: None for k in old.keys() - new.keys()}
        edits.update({k: v for k, v in new.items() if k not in old or old[k] != v})
        serial = self.hot['$serial']
        prior = before['graph']['events']
        events = after['graph']['events']
        for key in prior:
            if events.get(key) != prior[key]:
                seq = self.get('events/' + key)[0]
                edits['events/' + key] = None
                for index in _event_index(seq, prior[key]):
                    edits[index] = None
                if key in events:
                    _put_event(edits, key, seq, events[key])
        for key, event in events.items():
            if key not in prior:
                _put_event(edits, key, serial, event)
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
        return _hot(after, root, pulse, serial, self.hot['$custom'] if local else _custom(after))
