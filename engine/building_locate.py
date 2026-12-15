"""Read-only native placement lookup for the narrator, not a grant of perception.

Pass timeline.reader(db, node) as state to avoid loading the entire snapshot.
A validated full snapshot also works; a context/window is not a search root.
The caller supplies story.version for this save, branch and head in the same
read transaction. Cursors are consistency checks, never access credentials.
"""

from copy import deepcopy
from functools import cached_property
from hashlib import sha256
from heapq import merge
import json
import re

import blocks
from domains.lifecycle import public_placement
from observation import local_scene, position
from domains import property_lifecycle
from properties import properties
import timeline
from type_system.values import reference_target


HISTORY_WINDOW = 32
KEY = r'[a-z][a-z0-9_-]{0,47}'


def add_parser(subparsers):
    p = subparsers.add_parser('locate', allow_abbrev=False, help='在本分支头定位公开物品、受控者随身物品和场景细节')
    p.add_argument('--version', required=True, help='本档本分支 context 的版本')
    p.add_argument('--scope', choices=('narrator', 'observed'), default='narrator',
                   help='原生域公开位置，或收窄至受控者本地及直接授权来源')
    # The parent parser and HTTP service reserve args.name for the save slot.
    p.add_argument('--name', dest='term', help='名称或细节的场景键、细节键、公开文本，默认子串匹配')
    p.add_argument('--exact', action='store_true', help='整字段匹配')
    p.add_argument('--type', help='core.Item、core.Details 或具有可见标量的组件限定名')
    p.add_argument('--ref', help='item:物品 或 detail:场景:细节')
    p.add_argument('--generation', type=int, help='限定 item 引用的当前代次')
    p.add_argument('--scene', help='限定有效所在场景')
    p.add_argument('--limit', type=int, default=10, help='每页 1 至 100 条')
    p.add_argument('--cursor', help='原查询的 next_cursor')
    p.add_argument('--recent', type=int, default=0, help=f'按 item 引用回查最近 {HISTORY_WINDOW} 个节点内的动作数，最多 10 条')
    p.add_argument('--action-type', help='配合 --recent 过滤动作限定名')
    p.add_argument('--status', choices=('success', 'blocked'), help='配合 --recent 查询明确记录的动作状态')
    return p


def _validate(args, version):
    if not version or args.version != version:
        from story import VersionConflict
        raise VersionConflict('定位版本已变化，请重读本分支 context')
    if any(getattr(args, key, None) is not None for key in ('node', 'step', 'tag')):
        raise ValueError('locate 只查询当前分支头，不能指定历史节点')
    if not 1 <= args.limit <= 100 or not 0 <= args.recent <= 10:
        raise ValueError('--limit 限 1 至 100，--recent 限 0 至 10')
    if not (args.term or args.type or args.ref) or (args.exact and not args.term):
        raise ValueError('请指定 --name、--type 或 --ref；--exact 需要 --name')
    if args.term is not None and (not args.term.strip() or len(args.term) > 256):
        raise ValueError('名称不能为空或超过 256 字')
    for kind in (args.type, args.action_type):
        if kind is not None and (len(kind) > 81 or not re.fullmatch(r'[a-z][a-z0-9_]*\.[a-zA-Z][a-zA-Z0-9_]*', kind)):
            raise ValueError('类型须为限定名')
    if args.scene is not None and not re.fullmatch(KEY, args.scene):
        raise ValueError('场景键无效')
    if args.ref is not None and not re.fullmatch(f'item:{KEY}|detail:{KEY}:{KEY}', args.ref):
        raise ValueError('需要 item:物品 或 detail:场景:细节 引用')
    if args.generation is not None and (args.generation < 1 or not (args.ref or '').startswith('item:')):
        raise ValueError('--generation 需要 item 引用和正整数')
    if args.recent and (args.scope != 'narrator' or not (args.ref or '').startswith('item:')):
        raise ValueError('--recent 仅用于叙述者查询 item 引用')
    if (args.action_type or args.status) and not args.recent:
        raise ValueError('--action-type 和 --status 需要 --recent')
    if args.cursor is not None and not re.fullmatch('[0-9a-f]{64}', args.cursor):
        raise ValueError('定位游标无效')


class _Projection:
    """Read only room, item and actor blocks. Never resolve a tombstone as a live item."""

    def __init__(self, state, args):
        self.args = args
        self.view = state if isinstance(state, blocks.View) else None
        self.hot = self.view.hot if self.view else state
        self.who = self.hot['controlled_id']
        runtime = self.hot.get('evolution') or {}
        active = runtime.get('active')
        facet = runtime.get('facets', {}).get(active, {})
        layer = runtime.get('layers', {}).get(facet.get('layer'), {})
        self.native = not runtime or (facet.get('actor') == 'character:' + self.who and layer.get('space') == 'native')
        self.domain = self.who, active, facet.get('layer')

    def get(self, group, key):
        return self.view.get(f'{group}/{key}') if self.view else self.hot[group].get(key)

    def records(self, group, key=None):
        if key is not None:
            if (obj := self.get(group, key)) is not None:
                yield key, obj
        elif self.view:
            for path, obj in self.view.items(group + '/'):
                yield path.split('/', 1)[1], obj
        else:
            for key in sorted(self.hot[group]):
                yield key, self.hot[group][key]

    @cached_property
    def actor(self):
        return self.get('characters', self.who)

    @cached_property
    def held(self):
        return set(self.actor.get('inventory', ()))

    @cached_property
    def observed(self):
        rooms = {local_scene(self.actor)}
        for source in self.actor.get('observation_sources', ()):
            rooms.add(local_scene(self.get('characters', source)))
        return rooms - {None}

    @cached_property
    def rooms(self):
        if self.args.scene:
            return {self.args.scene} if self.allows(self.args.scene) else set()
        return self.observed if self.args.scope == 'observed' else None

    def allows(self, room):
        return bool(room and (not self.args.scene or room == self.args.scene)
                    and (self.args.scope == 'narrator' or room in self.observed))

    def placement(self, key, item):
        # @item also includes nested objects and other actors' inventories.
        # As in ObserverContext, neither a target chain nor a room index is a grant.
        if not item:
            return None
        loc = item.get('location')
        if not loc:
            if key not in self.held:
                return None
            room = position(self.actor)
            relation = 'held'
        else:
            room, relation = loc.get('scene'), loc.get('relation')
            if not public_placement(item, room):
                return None
        if not self.allows(room) or not (scene := self.get('scenes', room)):
            return None
        location = {'scene': room, 'relation': relation}
        if loc and loc.get('anchor') is not None:
            if loc['anchor'] not in (scene.get('facilities') or {}):
                return None
            location['anchor'] = loc['anchor']
        elif relation not in ('at', 'held'):
            return None
        return location

    def items(self):
        if self.args.ref:
            yield from self.records('items', self.args.ref[5:])
        elif self.view and self.rooms is not None:
            def keys(room):
                for _, key in self.view.items(f'@item/{room}/'):
                    yield key

            for key in merge(*(keys(room) for room in self.rooms)):
                yield key, self.get('items', key)
        else:
            yield from self.records('items')

    def scenes(self):
        if self.args.ref:
            room = self.args.ref.split(':')[1]
            if self.allows(room):
                yield from self.records('scenes', room)
        elif self.rooms is not None:
            for room in sorted(self.rooms):
                yield from self.records('scenes', room)
        else:
            yield from self.records('scenes')

    def summary(self, key, item, location):
        """Public scalars, plus observable ones in view. Omit even public references."""
        result = {}
        if item.get('temperature') is not None:
            result['temperature'] = item['temperature']
        ref = 'item:' + key
        components = self.hot['components'].get(ref, {})
        if not components and not item.get('extensions'):
            return result
        definitions = self.view.definitions if self.view else self.hot['definitions']
        state = {'definitions': definitions, 'items': {key: item}, 'components': {ref: components}}
        # Dormant CAS records carry absolute deadlines, not remaining_minutes.
        path = 'components/' + ref
        expiry = self.hot['tracking']['expiry'].get(path)
        if self.view and ('$expiry' in item or expiry):
            tracking = {'turn': self.hot['tracking']['turn'], 'expiry': {path: expiry.copy()} if expiry else {}}
            state.update(characters={}, relationships={}, scenes={}, passages={}, graph={'nodes': {}, 'edges': {}},
                         world={'elapsed_minutes': self.view.now}, tracking=tracking, components={ref: deepcopy(components)})
            property_lifecycle.decode_record(state, 'items/' + key, item)
            property_lifecycle.decode(state)
        for prop in properties(state, ref):
            visible = prop.audience == 'public' or (prop.audience == 'observable' and location['scene'] in self.observed)
            if (visible and prop.importance != 'none' and not reference_target(definitions, prop.type)
                    and type(prop.value) in (int, str, bool)):
                result[prop.key] = prop.value
        return result

    def matches(self):
        a = self.args
        term = a.term.casefold() if a.term else None

        def match(*values):
            return not term or any(term == s.casefold() if a.exact else term in s.casefold() for s in values)

        if a.type != 'core.Details' and not (a.ref or '').startswith('detail:'):
            for key, item in self.items():
                ref = 'item:' + key
                generation = self.hot['generations'].get(ref)
                if not generation or (a.generation and generation != a.generation) or not match(item['name']):
                    continue
                if not (location := self.placement(key, item)):
                    continue
                summary = self.summary(key, item, location)
                if a.type and a.type != 'core.Item' and not any(k.startswith(a.type + '.') for k in summary):
                    continue
                yield dict(kind='item', type='core.Item', ref=ref, generation=generation, name=item['name'],
                           location=location, summary=summary)
        if a.type not in (None, 'core.Details') or (a.ref or '').startswith('item:'):
            return
        for scene, obj in self.scenes():
            for key, text in sorted(obj.get('details', {}).items()):
                ref = f'detail:{scene}:{key}'
                if (not a.ref or ref == a.ref) and match(scene, key, text):
                    yield dict(kind='detail', type='core.Details', ref=ref, location={'scene': scene, 'key': key}, text=text)


def _recent(db, node, current, match):
    """No global outcome index: bound the parent walk and read hot receipts lazily."""
    a = current.args
    rows = []
    sql = timeline.ANCESTORS + 'SELECT id,step FROM path LIMIT ?'
    for key, step in db.execute(sql, (node, HISTORY_WINDOW)):
        past = current if key == node else _Projection(timeline.reader(db, key), a)
        if not past.native or past.domain != current.domain:
            break
        if past.hot['generations'].get(a.ref) != match['generation']:
            return rows, True
        for outcome in reversed(past.hot['turn']['outcomes']):
            if a.action_type and outcome['type'] != a.action_type:
                continue
            status = outcome['captured'].get('status')
            if a.status and status != a.status:
                continue
            roles, gens = outcome['roles'], outcome['generations']
            if a.ref not in roles.values():
                continue
            # Only expose co-participants visible at BOTH endpoints, in the same incarnation.
            public = {}
            for role, ref in roles.items():
                if not ref.startswith('item:') or not gens.get(role):
                    continue
                item = ref[5:]
                if all(p.hot['generations'].get(ref) == gens[role] and p.placement(item, p.get('items', item))
                       for p in (current, past)):
                    public[role] = ref
            if a.ref in public.values():
                rows.append(dict(node=key, step=step, id=outcome['id'], type=outcome['type'], at=outcome['at'],
                                 roles=public, generations={r: gens[r] for r in public}))
                if status in ('success', 'blocked'):
                    rows[-1]['status'] = status
                if len(rows) == a.recent:
                    return rows, False
        if not step:
            return rows, True
    return rows, False


def query(state, args, db, node, agent_version):
    _validate(args, agent_version)
    projection = _Projection(state, args)
    coverage = dict(scope=args.scope, scene=args.scene, projection='native.public+controlled_inventory',
                    name=args.term, exact=args.exact, type=args.type, ref=args.ref, generation=args.generation)
    result = dict(version=agent_version, node=node, coverage=coverage, complete=False, next_cursor=None, matches=[])
    if (not projection.native or projection.rooms == set()
            or (args.scene and not projection.get('scenes', args.scene))):
        coverage['projection'] = None
        return result

    # Hash only the requested scope and the last *authorized* key, never a snapshot or raw offset.
    seed = json.dumps([agent_version, node, projection.domain, coverage, args.limit, args.recent, args.action_type, args.status])

    def cursor(row):
        return sha256((seed + row['ref']).encode()).hexdigest()

    pending = args.cursor
    rows = result['matches']
    for row in projection.matches():
        if pending:
            if cursor(row) == pending:
                pending = None
            continue
        if len(rows) == args.limit:
            result['next_cursor'] = cursor(rows[-1])
            break
        rows.append(row)
    if pending or (args.cursor and not rows):
        raise ValueError('定位游标无效或查询范围已变化')
    result['complete'] = not result['next_cursor'] and bool(rows or not args.term or args.exact)
    if args.recent and rows:
        actions, complete = _recent(db, node, projection, rows[0])
        result['recent'] = dict(actions=actions, complete=complete, window=HISTORY_WINDOW)
    return result
