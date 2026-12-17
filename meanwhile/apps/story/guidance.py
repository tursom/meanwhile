"""Prompt slices and player-facing text from authorized projections only."""
import json
from typing import Literal

from pydantic import TypeAdapter

from meanwhile.contracts import ApplyOutcome, QueryOutcome, Value

Stage = Literal['context', 'turn', 'verify', 'casting', 'author']
_instructions = {
    'context': '按人物各自的感知和记忆叙述。把玩家对主持人的指导与角色台词分开。',
    'turn': '只推进玩家明确尝试的行动。遇到需要玩家决定的事项时暂停，保留选择。',
    'verify': '核对预演中的中断、效果和版本。改稿后重新预演，不能把预演当作已发生的事实。',
    'casting': '只询问尚未回答的创角问题。展示选角预演中的身份、关系变化和警告，等待确认。',
    'author': '展示目标、版本、变化、期限、可见性、修改权及自动效果。仅在玩家明确确认同一批修改后提交。',
}
_outcome = TypeAdapter(QueryOutcome | ApplyOutcome)


def _text(value: Value) -> str:
    if value.t == 'str':
        return value.v
    if value.t == 'list':
        return '\n'.join(_text(item) for item in value.v)
    if value.t == 'map':
        for field in ('rendered', 'narration'):
            if field in value.v:
                return _text(value.v[field])
        return '\n'.join(f'{name}　{_text(item)}' for name, item in value.v.items())
    return json.dumps(value.model_dump(mode='json')['v'], ensure_ascii=False)


class GuidanceService:
    def prompt(self, stage: Stage, projection: Value, *, player_input: str = '') -> dict:
        """Build an InferencePort prompt_slice, keeping game data out of instructions."""
        return {'instructions': _instructions[stage], 'player_input': player_input,
                'projection': projection.model_dump(mode='json')}

    def render(self, outcome: QueryOutcome | ApplyOutcome | dict) -> str:
        result = _outcome.validate_python(outcome)
        if result.status == 'committed':
            return _text(result.view_data)
        if result.status == 'done':
            text = _text(result.data)
            return text if result.complete else f'【资料不完整】\n{text}'
        if result.status == 'suspended':
            return '【等待裁决】请先处理待答事项，再继续本次操作。'
        return '【查询未完成】等待外部资料。'
