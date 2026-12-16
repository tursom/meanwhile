"""Extract a reusable opening graph from an explicit node into the owner's library."""

from collections import OrderedDict
from contextlib import contextmanager, nullcontext
from copy import deepcopy
from dataclasses import dataclass, field
from hashlib import sha256
import secrets
from threading import Lock
import time
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Path, Response
from pydantic import BaseModel, Field, StrictBool

import engine_bridge as bridge
import portable
import resource_catalog
import resource_library as library
import state as engine_state
import stdlib
from user_scope import current
from . import save_export_graph as graph
from .maintenance import _thaw_size
from .save_export_graph import Inspect, Selection
from .service import engine_lock


TTL = 600
MAX_PLANS = 256
Node = Annotated[int, Path(ge=0, le=2**63 - 1)]


class Ticket(BaseModel, extra='forbid', strict=True):
    preview_id: str = Field(pattern='^[0-9a-f]{64}$')
    manifest_sha256: str = Field(pattern='^[0-9a-f]{64}$')


class Confirmation(Ticket):
    confirm: StrictBool


class Target(Ticket):
    story_id: graph.Identifier
    start: str | None = None
    bindings: dict[str, graph.Identifier] = Field(default_factory=dict, max_length=128)
    replace: dict[str, graph.Identifier] = Field(default_factory=dict, max_length=16)
    packages: list[resource_catalog.PackageId] = Field(default_factory=list, max_length=128)
    answers: dict = Field(default_factory=dict)
    seed: int | None = None


@dataclass
class Plan:
    target: tuple[str, int, str]
    selection: Selection
    origin: tuple[str, str]
    revision: str
    package_id: str
    resource_id: str
    digest: str
    expires: float
    written: bool = False
    lock: Lock = field(default_factory=Lock)


def _storage():
    storage = current()
    if storage is None:
        raise HTTPException(401, '需要登录')
    return storage


def _owner():
    storage = _storage()
    return (storage.deployment_id, storage.user_id, storage.principal.auth_epoch, storage.principal.user_epoch)


def _read(target, extra=()):
    name, node, who = target
    path = bridge._slot_path(name)
    try:
        source = bridge.archive.stored(path)
        if source is None:
            raise HTTPException(404, '存档不存在')
        size = _thaw_size(path, source)
        reserve = _storage().reserve(size) if size else nullcontext()
        with reserve, bridge._open_db(path, 'ro') as db, db:
            db.begin()
            identity = db.catalog()['save_id']
            if not identity:
                raise ValueError('缺少存档标识')
            view = bridge.tree.reader(db, node)
            state = view.full()
            if who not in state['characters']:
                raise HTTPException(404, '该节点没有此角色')
            actors = graph.select(state['characters'], [who, *extra], 'characters')
            # Bind the source token to the private projection too, independent of which actors were selected.
            origin = identity, bridge.tree._digest([state, view.root])
            recall = {(key, state['generations']['character:' + key]):
                      [m['summary'] for m in bridge.engine_story.subjective_memories(view, key, 100)]
                      for key, actor in actors.items() if 'cognition.Memory' in actor['capabilities']}
            return origin, state, recall
    except (ValueError, KeyError, TypeError, OSError) as exc:
        # Never expose raw validation errors from a private snapshot.
        raise HTTPException(400, '无法核验存档或还原指定节点') from exc


def _dependencies(workspace, manifest, data):
    closed = {}
    todo = list(manifest['requires'])
    while todo:
        name = todo.pop()
        if name in closed:
            continue
        source = workspace.sources.get(name)
        graph.check(source, f'requires.{name} 缺少完整依赖包')
        closed[name] = resource_catalog.parse_manifest(source.raw)
        todo.extend(closed[name].get('requires', {}))
    catalog = resource_catalog.load_closed(closed)
    for component, lock in (data or {}).get('definitions', {}).items():
        for name, expected in lock.get('packages', {}).items():
            actual = catalog['packages'].get(name, {})
            graph.check(all(actual.get(k) == v for k, v in expected.items()),
                        f'components.{component} 依赖 {name} 的版本、身份或定义已变化')
    return closed


def _trial(manifest, deps, data, standalone, capabilities):
    """Exercise the real casting path in a closed world. Fixtures never enter the export."""
    draft = deepcopy(manifest)
    key = draft['id']
    cast = dict(data['cards'])
    rooms = {'arrival': {'name': '起点'}}
    bindings = {}
    for slot, kind in data['slots'].items():
        bindings[slot] = slot
        if kind == 'scene':
            rooms[slot] = {'name': '出口'}
        else:
            cast[slot] = cast['c1']
    layout = {'scenes': rooms, 'passages': {}}
    map_id = graph.resource(draft, 'Map', 'narrative.Map', layout)
    allowed = {'spatial.Located', 'perception.Local', 'cognition.Memory', 'cognition.Skills', 'social.Relations',
               'inventory.Carrier', 'anatomy.Hands', 'equipment.Wearable', 'biology.Body', 'anatomy.Pose',
               'anatomy.Expression'}
    prototypes = {who: 'world.Actor' + str(i) for i, who in enumerate(cast, 1)}
    archetypes = {name: {'capabilities': sorted(allowed.intersection(capabilities.get(who, ['social.Relations'])))}
                  for who, name in prototypes.items()}
    modules = sorted({'spatial', 'social', 'cognition', 'equipment', 'inventory', 'biology', 'anatomy', 'perception'}
                     | {name.partition('.')[0] for name in data['definitions'] if name.partition('.')[0] in stdlib.MODULES})
    world = graph.resource(draft, 'World', 'narrative.World', {
        'name': draft['name'], 'slug': key, 'layout': map_id, 'lore': {},
        'stdlib': modules, 'archetypes': archetypes})
    start = {'scene': 'arrival'}
    graph.resource(draft, 'Story', 'narrative.Story', {
        'name': draft['name'], 'slug': key, 'world': world, 'cast': cast, 'initial_control': 'c1',
        'cast_archetypes': prototypes, 'default_start': '开局', 'starts': {'开局': start}})
    mount = {'resource': key + '.Opening', 'bindings': bindings, 'replace': {k: k for k in data['cards']}}
    with bridge.setting.use_manifests({**deps, key: draft}):
        snap = engine_state.initial(story_id=key, seed=0, casting={'openings': {'start': mount}})
    if not standalone:
        return
    # Materialize ordinary native start fields, not a serialized snapshot or target control grant.
    graph.check(not any(r['type'] in ('core.System', 'core.Rule', 'core.RuleSet', 'core.GraphProgram')
                        for dep in deps.values() for r in dep['resources']), '独立故事不能自动启用上游系统或规则')
    layout['scenes'] = {k: {f: v for f, v in room.items() if f not in ('last_updated', 'extensions') and v is not None}
                        for k, room in snap['scenes'].items()}
    layout['passages'] = snap['passages']
    start.update(items=snap['items'], relationships=snap['relationships'], components=snap['components'],
                 graph={'events': snap['graph']['events']}, characters={})
    for who, actor in snap['characters'].items():
        start['characters'][who] = {k: actor[k] for k in ('spatial', 'knowledge', 'skills', 'inventory', 'hands',
                                                          'outfit', 'body', 'extensions') if actor.get(k)}
    manifest['resources'].extend(draft['resources'][-3:])


def _candidate(workspace, state, recall, who, choice, package_id, resource_id):
    key = resource_catalog.player_id(package_id)
    if key in workspace.sources:
        raise HTTPException(409, '目标包已存在，请重新预览')
    builtin = workspace.sources.get('narrative')
    if not builtin or builtin.namespace is not None:
        raise HTTPException(400, '缺少内置 narrative 包')
    narrative = resource_catalog.parse_manifest(builtin.raw)
    pinned = state['resources']['catalog']['packages'].get('narrative')
    if pinned:
        actual = resource_catalog.load_closed({'narrative': narrative})['packages']['narrative']
        graph.check(pinned['digest'] == actual['digest'], 'requires.narrative 与来源冻结修订不一致')
    card = key + '.Character'
    manifest = {
        'format': resource_catalog.FORMAT, 'package_id': package_id, 'id': key,
        'version': '1.0.0',
        'requires': {'narrative': narrative['version']},
        'dependency_ids': {'narrative': narrative['package_id']},
        'resources': [],
    }
    data, report = graph.extract(manifest, state, recall, who, choice, resource_id)
    manifest['name'] = manifest['resources'][0]['data']['identity']['name'].strip()
    deps = _dependencies(workspace, manifest, data)
    if data:
        capabilities = {local: state['characters'][source]['capabilities']
                        for source, local in report['local_ids']['characters'].items()}
        _trial(manifest, deps, data, choice.standalone, capabilities)
        if choice.standalone:
            report['story_id'] = key
    source = library._Source(bridge._dump_yaml(manifest), resource_catalog.workspace_namespace(key, player=True))
    graph.check(len(source.raw.encode()) <= 512 * 1024, '导出超过 512 KiB 预算，请减少对象')
    # Verify the actual serialized card in isolation, then check workspace-wide conflicts.
    parsed = resource_catalog.parse_manifest(source.raw)
    if parsed != manifest:
        raise HTTPException(400, '清单序列化改变了内容')
    catalog = resource_catalog.load_closed({**deps, key: parsed})
    bridge.setting.load_card(card, catalog)
    if data:
        report['assembly'] = portable.options(catalog)[report['opening']]
    if choice.standalone:
        with bridge.setting.use_manifests({**deps, key: parsed}):
            engine_state.initial(story_id=key, seed=0)
    library._view({**workspace.sources, key: source}, changed=key)
    return key, source, sha256(source.raw.encode()).hexdigest(), report


def _snapshot():
    with library._workspace() as (_, workspace):
        return workspace


def _verified(plan):
    with engine_lock, bridge.slots_lock():
        try:
            origin, state, recall = _read(plan.target, plan.selection.characters)
            source = bridge.archive.existing(bridge._slot_path(plan.target[0]))
            stamp = bridge.archive.revision(source)
        except HTTPException as exc:
            if exc.status_code not in (400, 404):
                raise
            raise HTTPException(409, '来源已不可核验，请重新预览') from exc
        if plan.origin != origin:
            raise HTTPException(409, '来源已变化，请重新预览')
    workspace = _snapshot()
    workspace.check_revision(plan.revision)
    key, candidate, digest, report = _candidate(workspace, state, recall, plan.target[2], plan.selection,
                                                plan.package_id, plan.resource_id)
    if digest != plan.digest or plan.expires <= time.monotonic():
        raise HTTPException(409, '预览已变化或过期，请重新预览')
    return (source, stamp), workspace, key, candidate, report


def router():
    api = APIRouter(prefix='/saves/{name}/nodes/{node}/characters/{who}/export', tags=['admin'])
    # Only this server instance can issue or consume a plan. Do not retain save snapshots.
    plans: dict[tuple, OrderedDict[str, Plan]] = {}
    cache_lock = Lock()

    def remember(plan):
        owner = _owner()
        token = secrets.token_hex(32)
        with cache_lock:
            now = time.monotonic()
            for key, bucket in list(plans.items()):
                while bucket and next(iter(bucket.values())).expires <= now:
                    bucket.popitem(last=False)
                if not bucket:
                    del plans[key]
            bucket = plans.setdefault(owner, OrderedDict())
            while len(bucket) >= MAX_PLANS:
                bucket.popitem(last=False)
            bucket[token] = plan
        return token

    def lookup(body, target):
        owner = _owner()
        with cache_lock:
            plan = plans.get(owner, {}).get(body.preview_id)
        if (not plan or plan.expires <= time.monotonic() or plan.target != target
                or not secrets.compare_digest(plan.digest, body.manifest_sha256)):
            raise HTTPException(409, '预览已过期或与确认内容不符，请重新预览')
        return plan

    @contextmanager
    def locked_plan(body, target):
        plan = lookup(body, target)
        try:
            with plan.lock:
                lookup(body, target)
                yield plan
        except library.RevisionConflict as exc:
            raise HTTPException(409, '资源库或目标已变化，请重新预览') from exc

    @api.post('/options')
    def options(name: str, node: Node, who: str, body: Inspect, response: Response):
        target = (name, node, who)
        _storage()
        with engine_lock, bridge.slots_lock():
            origin, state, recall = _read(target, body.characters)
        response.headers['Cache-Control'] = 'no-store'
        return {**graph.inspect(state, recall, who, body.characters), 'source_token': _token(target, origin)}

    @api.post('/preview')
    def preview(name: str, node: Node, who: str, body: Selection, response: Response):
        target = (name, node, who)
        storage = _storage()
        with engine_lock, bridge.slots_lock():
            origin, state, recall = _read(target, body.characters)
        generation = state['generations']['character:' + who]
        response.headers['Cache-Control'] = 'no-store'
        if body.source_token and body.source_token != _token(target, origin):
            raise HTTPException(409, '来源已变化，请重新选择')
        package_id, resource_id = str(uuid4()), str(uuid4())
        workspace = _snapshot()
        key, source, digest, report = _candidate(workspace, state, recall, who, body, package_id, resource_id)
        revision = library._revision(workspace.sources)
        with storage.publication():
            token = remember(Plan(target, body, origin, revision, package_id, resource_id, digest, time.monotonic() + TTL))
        return {'preview_id': token, 'manifest_sha256': digest, 'expires_in': TTL,
                'node': node, 'character': who, 'generation': generation,
                'kind': ('story' if body.standalone else 'scene' if body.scenes else 'ensemble' if body.characters
                         else 'snapshot' if body.snapshot or report else 'template'), 'selection': body, **report,
                'package': key, 'card': key + '.Character', 'manifest': source.raw,
                'excluded': ['私密设定、对话日志、全局摘要与他人视角', '资金、待办、原型、控制权与未选字段']}

    @api.post('/target')
    def target_preview(name: str, node: Node, who: str, body: Target):
        with locked_plan(body, (name, node, who)) as plan:
            if plan.written:
                raise HTTPException(409, '已创建，请直接在选角中预览')
            _, workspace, key, source, report = _verified(plan)
            graph.check('opening' in report, '请先选择生成可装配开局')
            manifests = {k: resource_catalog.parse_manifest(v.raw) for k, v in workspace.sources.items()}
            manifests[key] = resource_catalog.parse_manifest(source.raw)
            roots = [k for k, m in manifests.items() if any(r['type'] == 'narrative.Story'
                     and r['data'].get('slug') == body.story_id for r in m['resources'])]
            graph.check(len(roots) == 1, '目标故事不存在或有歧义')
            selected = resource_catalog.load_closed(manifests, [key, *roots, *body.packages])['packages']
            mount = {'resource': report['opening'], 'revision': report['assembly']['revision'],
                     'bindings': body.bindings, 'replace': body.replace}
            casting = {'packages': body.packages, 'openings': {'guest': mount}}
            with bridge.setting.use_manifests({k: manifests[k] for k in selected}):
                return bridge.casting_engine.preview(body.story_id, start=body.start, answers=body.answers,
                                                     seed=body.seed, casting=casting)

    @api.post('/apply')
    def apply(name: str, node: Node, who: str, body: Confirmation, response: Response):
        if not body.confirm:
            raise HTTPException(400, '须明确确认这份预览')
        target = (name, node, who)
        with locked_plan(body, target) as plan:
            replay = plan.written
            key = resource_catalog.player_id(plan.package_id)
            if not replay:
                (slot, stamp), _, key, source, _ = _verified(plan)
                # Final order: authorization, public/private resources, engine, slots.
                with (_storage().publication(), library._workspace() as (parent, workspace),
                      engine_lock, bridge.slots_lock()):
                    lookup(body, target)
                    workspace.check_revision(plan.revision)
                    if (bridge.archive.stored(bridge._slot_path(name)) != slot or bridge.archive.revision(slot) != stamp
                            or key in workspace.sources or source.namespace is None):
                        raise HTTPException(409, '来源或目标已变化，请重新预览')
                    library._store(parent, workspace, key, source)
                    plan.written = True
            response.headers['Idempotency-Replayed'] = str(replay).lower()
            return {'package': key, 'card': key + '.Character', 'manifest_sha256': plan.digest}

    return api


def _token(target, origin):
    return bridge.tree._digest([_owner(), target, origin])
