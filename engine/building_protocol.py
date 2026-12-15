"""Agent exchange around a turn. Never insert host fields into the Turn schema."""

from dataclasses import dataclass
from hashlib import sha256
import json
from typing import Literal

from pydantic import Field

from action_contract import ActionId, Strict


PROTOCOL = 'building/1'
PRESENTATION = {'pose', 'pose_brief', 'posture', 'expression', 'gaze', 'gaze_scene'}


class PreviewRequired(ValueError):
    def __init__(self, reason):
        super().__init__('preview_required（未写入）：' + reason)


class Reply(Strict):
    action_id: ActionId
    source_matches: bool


class Envelope(Strict):
    protocol: Literal['building/1']
    draft: dict
    replies: dict[str, Reply] = Field(default_factory=dict, max_length=32)
    ticket: str | None = Field(None, pattern=r'^[a-f0-9]{64}$')


def binding(state):
    spec = state.get('resources', {}).get('building', {})
    return spec if spec.get('enabled') else None


def guide(state):
    spec = binding(state)
    scene = (state['characters'][state['controlled_id']].get('spatial') or {}).get('scene')
    keys = state['scenes'].get(scene, {}).get('details', {})
    info = {'protocol': PROTOCOL, 'guidance': spec.get('guidance', ''),
            'completion': spec['policies'].get(scene, 'forbidden'),
            'templates': list(spec.get('templates', {}))[:24],
            'listed': spec.get('catalog', {}).get(scene, []),
            'sources': [key for key in keys if f'{scene}.{key}' in spec.get('sources', {})],
            'groups': {key: spec['groups'][f'{scene}.{key}']['revision'] for key in keys
                       if f'{scene}.{key}' in spec.get('groups', {})},
            'actions': {'building.Materialize': 'actor + params: item,detail（集合加 revision）或 item,template；普通物品可加 lifecycle'}}
    if 'ordinary' in spec.get('templates', {}) and info['completion'] == 'commonsense':
        info['actions']['building.Materialize'] += '；ordinary 可加 name'
    if spec.get('recipes'):
        info['recipes'] = list(spec['recipes'])[:24]
        info['actions'].update({'building.Prepare': 'actor,ingredient + params: detail,item,recipe,product',
                                'building.Process': 'actor,device,ingredient + params: recipe,product',
                                'building.Drain': 'actor,device'})
    return info


def unpack(raw):
    if isinstance(raw, dict) and 'protocol' in raw:
        return Envelope.model_validate(raw)
    return Envelope(protocol=PROTOCOL, draft=raw)


def _digest(*parts):
    return sha256(json.dumps(parts, sort_keys=True, allow_nan=False, separators=(',', ':')).encode()).hexdigest()


def _expand(draft):
    """Expand an explicitly requested preparation, never auto-fill or fetch ingredients."""
    actions = draft.get('actions')
    if 'advance' in draft or not isinstance(actions, list):
        return draft
    expanded = []
    for op in actions:
        if not isinstance(op, dict) or op.get('type') != 'building.Prepare':
            expanded.append(op)
            continue
        from action_contract import Action
        request = Action.model_validate(op)
        params = request.params.copy()
        roles = request.roles.copy()
        if 'detail' in params:
            if 'device' in roles or 'actor' not in roles or not isinstance(params.get('item'), str):
                raise ValueError('晋升时需要 actor、detail 和 item，不能同时引用已有设备')
            item = params.pop('item')
            expanded.append({'id': request.id + '_source', 'type': 'building.Materialize',
                             'roles': {'actor': roles['actor']}, 'params': {'detail': params.pop('detail'), 'item': item}})
            roles['device'] = 'item:' + item
        expanded.append({**op, 'type': 'building.Process', 'roles': roles, 'params': params})
    return {**draft, 'actions': expanded}


def _simple(draft):
    if set(draft) - {'input', 'narration', 'minutes', 'changes'}:
        return False
    changes = draft.get('changes', {})
    return (isinstance(changes, dict) and not (changes.keys() - {'characters'}) and
            isinstance(changes.get('characters', {}), dict) and all(
                isinstance(edit, dict) and not (edit.keys() - PRESENTATION)
                for edit in changes.get('characters', {}).values()))


def _review_targets(after, spec):
    """Use the evidence captured at execution, not the actor's final location."""
    strict = set(spec.get('strict_scenes', ()))
    for outcome in after['turn']['outcomes']:
        if outcome['type'] != 'building.Materialize':
            continue
        facts = outcome['captured']
        if 'source' not in facts:
            continue
        source = facts['source']
        if source['scene'] in strict or facts['ambiguous']:
            text = next(effect['before'] for effect in outcome['effects']
                        if effect['field'] == 'details.' + source['key'])
            yield {'action_id': outcome['id'], 'actor': outcome['roles']['actor'], **source,
                   'text': text, 'item': outcome['params']['item']}


def _automatic(before, after, report):
    if report and (report.get('status') == 'interrupted' or report.get('executed') or
                   report.get('director', {}).get('requests')):
        return True
    world = after['world']
    if (after['turn'].get('evolution_report', {}).get('interrupted') or
            after['turn']['outcomes'] or after.get('resources', {}).get('events') or
            any(x['due'] <= world['elapsed_minutes'] for x in before['pending'])):
        return True
    return (before['items'] != after['items'] or before['characters'].keys() != after['characters'].keys()
            or before['timers'].keys() != after['timers'].keys())


@dataclass
class Review:
    envelope: Envelope
    version: str
    draft: dict

    @classmethod
    def prepare(cls, state, raw, version):
        if not binding(state):
            if isinstance(raw, dict) and 'protocol' in raw:
                raise ValueError('本档未装配世界构建协议')
            return None
        envelope = unpack(raw)
        return cls(envelope, version, _expand(envelope.draft))

    def local_candidate(self):
        return not self.envelope.replies and not self.envelope.ticket and _simple(self.draft)

    def evaluate(self, before, after, report=None, *, commit=False):
        spec = binding(before)
        plan = {key: value for key, value in self.draft.items() if key != 'narration'}
        replies = self.envelope.replies
        # A task is stable across prose edits. A preview receipt, in contrast, covers the final prose too.
        basis = _digest(PROTOCOL, self.version, spec, plan)
        tasks = {}
        if 'advance' not in self.draft:
            for target in _review_targets(after, spec):
                task_id = _digest(basis, target)[:32]
                tasks[task_id] = target
        if replies.keys() - tasks.keys():
            raise ValueError('世界构建答复过期或任务不匹配，请移除旧答复重新预演')
        for key, reply in replies.items():
            if reply.action_id != tasks[key]['action_id'] or not reply.source_matches:
                raise ValueError('来源不匹配，请修正晋升动作或放弃该操作')
        requests = [{'task_id': key, 'kind': 'source_match', 'projection': target,
                     'question': '核对该公开背景是否就是本次操作对象；不符时修改草稿。',
                     'reply': {'action_id': target['action_id'], 'source_matches': True}}
                    for key, target in tasks.items() if key not in replies]
        required = not _simple(self.draft) or _automatic(before, after, report)
        result = {'protocol': PROTOCOL, 'path': 'review' if tasks else 'preview' if required else 'direct',
                  'requests': requests}
        if requests:
            if commit:
                raise PreviewRequired('缺少来源核对答复，先用 graph preview --brief 领取并回答任务')
            return result
        if required:
            # Consistency checksum, not an authorization credential. Always re-run the actual engine checks.
            ticket = _digest(basis, self.envelope.draft, {k: r.model_dump() for k, r in replies.items()},
                             after['turn'], after['world'], after['resources'].get('events', []))
            if commit and ticket != self.envelope.ticket:
                raise PreviewRequired('先预演同一版本与草稿，提交时附 building.ticket')
            result['ticket'] = ticket
        return result
