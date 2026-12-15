"""Author-only edits on a full working snapshot. No turn or timeline writes."""

from typing import Annotated, Literal

from pydantic import AliasChoices, Field, MISSING, TypeAdapter

from author_contract import AuthorState, Text
from contracts import Strict, for_registry
import scenes
from setting import Identifier, pinned_story
from state import character, require
from type_system.capabilities import fields_for, seed
from type_system.registry import Qualified


OPS = {'capability', 'embody', 'control'}


class _ActorOp(Strict):
    who: Text = Field(validation_alias=AliasChoices('who', 'target'))


class _Capability(_ActorOp):
    op: Literal['capability']
    add: list[Qualified] = []
    remove: list[Qualified] = []
    scene: Identifier | MISSING = MISSING
    sources: list[Identifier] | MISSING = Field(
        default=MISSING, validation_alias=AliasChoices('sources', 'observation_sources'))


class _Embody(Strict):
    op: Literal['embody']
    target: Text = Field(validation_alias=AliasChoices('target', 'ref'))
    id: Identifier
    name: Text | MISSING = MISSING
    control: bool = False


class _Control(_ActorOp):
    op: Literal['control']


_OP = TypeAdapter(Annotated[_Capability | _Embody | _Control, Field(discriminator='op')])


def _avatars(state):
    author = state.get('author')
    require(isinstance(author, dict) and isinstance(author.get('avatars'), dict), '缺少 author.avatars 绑定表')
    return author['avatars']


def validate(state):
    """Check bindings against the complete snapshot, not a local perception slice."""
    avatars = AuthorState(avatars=_avatars(state)).avatars
    if not avatars:
        return
    from authoring import exists

    reserved = pinned_story(state).cast.keys() | state['visitors'].keys() | {'external'}
    require(not avatars.keys() & reserved, '化身不能占用原生人物、访客或保留 ID')
    bound = [ref for ref in avatars.values() if ref is not None]
    require(len(set(bound)) == len(bound), '同一实体不能重复绑定化身')
    for who, ref in avatars.items():
        actor = state['characters'].get(who)
        require(actor is not None and actor['profile']['id'] == who and actor['archetype'] == 'core.Entity',
                f'化身人物不存在或身份不匹配：{who}')
        if ref is None:
            continue
        require(not (ref.startswith('character:') and ref.removeprefix('character:') in avatars),
                '不能将化身绑定到自身或其他化身')
        require(exists(state, ref), f'化身绑定的实体不存在：{ref}')


def detach_missing(previous, state):
    """An incarnation can end without destroying its independently controlled mind."""
    from authoring import exists

    for who, ref in previous.get('author', {}).get('avatars', {}).items():
        if ref and (not exists(state, ref) or previous['generations'].get(ref) != state['generations'].get(ref)):
            state['author']['avatars'][who] = None


def _pose(event, who):
    task = event['task']
    return task['kind'] == 'pose' and task['target'] == who


def _control(state, who):
    require(who != state['controlled_id'], '已经在控制该人物')
    state['controlled_id'] = who
    state['pending'] = [event for event in state['pending'] if not _pose(event, who)]
    scenes.sync_location(state)


def _embody(state, op):
    who = op.id
    require(who not in state['characters'] and who not in _avatars(state), '实例 ID 已被占用')
    name = who if op.name is MISSING else op.name
    actor = character({'schema_version': 1, 'id': who, 'identity': {'name': name}})
    state['characters'] = {**state['characters'], who: actor}
    state['author'] = {**state['author'], 'avatars': {**_avatars(state), who: op.target}}
    validate(state)
    if op.control:
        _control(state, who)


def _check_removal(state, who, actor, removed, fields, model):
    if 'social.Relations' in removed:
        require(not any(who in pair.split('->') for pair in state['relationships']), '请先解除人物关系')
    if fields & {'pose', 'spatial'}:
        require(not any(_pose(event, who) for event in state['pending']), '人物仍有待执行的 pose 任务')
    if fields & {'inventory', 'spatial'}:
        require(not actor.get('inventory'), '请先转移或放下随身物品')
    if not fields:
        return

    # Compare against contract-expanded seeds, including nested optional fields.
    defaults = character(actor['profile'], capabilities=actor['capabilities'])
    if 'spatial' in defaults:
        defaults['spatial']['scene'] = scenes.where(state, who)
    baseline = model.model_validate(defaults).model_dump(mode='json')
    changed = sorted(key for key in fields if actor[key] != baseline[key])
    require(not changed, f'卸载会丢失非初始状态，请先处理：{changed}')


def _capability(state, who, op):
    actor = state['characters'][who]
    current = actor['capabilities']
    removed = set(op.remove)
    require(len(removed) == len(op.remove) and removed <= set(current), '卸载的能力重复或未挂载')
    require(not removed.intersection(op.add), '不能同时增减同一能力')
    names = [name for name in current if name not in removed] + op.add
    rules = for_registry(state['definitions'])
    fields = fields_for(names, rules.modules)
    dropped = fields_for(current, rules.modules) - fields
    model = rules.resolve('core.Character')
    _check_removal(state, who, actor, removed, dropped, model)

    # Seed the complete dependency set, but never reset retained fields.
    updated = {**seed(actor['profile'], names), **actor, 'capabilities': names}
    for key in dropped:
        del updated[key]
    require((op.scene is not MISSING) == ('spatial.Located' in op.add),
            '仅新增 spatial.Located 时必须指定 scene，已有位置请用路线移动')
    if op.scene is not MISSING:
        updated['spatial']['scene'] = op.scene
    if op.sources is not MISSING:
        require('perception.Network' in names, '指定 sources 需要 perception.Network')
        updated['observation_sources'] = op.sources
    require(updated != actor, '能力和感知授权没有变化')
    updated = model.model_validate(updated, context=state).model_dump(mode='json')
    state['characters'] = {**state['characters'], who: updated}
    scenes.sync_location(state)
    # Also check other observers, gaze targets, hands, ownership and item rooms.
    scenes.validate(state)


def apply(state, op: dict):
    """Apply one authorized management operation; caller owns the batch and commit."""
    request = _OP.validate_python(op)
    _avatars(state)
    draft = {**state, 'world': state['world'].copy()}
    if isinstance(request, _Embody):
        _embody(draft, request)
    else:
        who = request.who.removeprefix('character:')
        require(who in state['characters'], f'未知人物：{who}')
        if isinstance(request, _Control):
            _control(draft, who)
        else:
            _capability(draft, who, request)
    state.update(draft)
