"""Strict turn prose, payment references and player-facing Markdown."""

import re
from typing import Annotated, Literal

from pydantic import AfterValidator, ConfigDict, Field, TypeAdapter, ValidationInfo
from typing_extensions import NotRequired, TypedDict

from type_system.registry import Qualified


def _custom(name: str) -> str:
    if name.startswith('narrative.'):
        raise ValueError('narrative 命名空间仅供内置正文块使用')
    return name


def _speaker(who: str, info: ValidationInfo) -> str:
    if info.context is not None and who not in info.context.get('characters', {}):
        raise ValueError(f'正文发言者不存在：{who}')
    return who


Text = Annotated[str, Field(strict=True, pattern=r'\S')]
Speaker = Annotated[Text, AfterValidator(_speaker)]
CustomName = Annotated[Qualified, AfterValidator(_custom),
                       Field(json_schema_extra={'not': {'pattern': r'^narrative\.'}})]
Style = Literal['novel', 'script', 'dialogue']
Format = Literal['quote', 'italic', 'bold', 'plain']
_formats = TypeAdapter(dict[CustomName, Format])


class _Block(TypedDict):
    __pydantic_config__ = ConfigDict(strict=True, extra='forbid', hide_input_in_errors=True)


class TextBlock(_Block):
    type: Literal['narrative.Paragraph', 'narrative.Action', 'narrative.Sound', 'narrative.Heading']
    text: Text


class Dialogue(_Block):
    type: Literal['narrative.Dialogue']
    speaker: Speaker
    text: Text
    language: NotRequired[Annotated[str, Field(pattern=r'^[a-z]{2,3}(-[A-Za-z0-9]{2,8})*$')]]
    translation: NotRequired[Text]


class Utterance(_Block):
    type: Literal['narrative.Utterance']
    action: Text
    anonymous: NotRequired[bool]
    subjective: NotRequired[bool]


class AttributedText(_Block):
    type: Literal['narrative.Thought', 'narrative.Message', 'narrative.Letter']
    speaker: NotRequired[Speaker]
    text: Text


class SceneBreak(_Block):
    type: Literal['narrative.SceneBreak']


class Event(_Block):
    type: Literal['narrative.Event']
    payment: Annotated[int, Field(ge=0)]


class CustomBlock(_Block):
    type: CustomName
    text: Text


Builtin = Annotated[TextBlock | Dialogue | AttributedText | SceneBreak | Event, Field(discriminator='type')]
Narration = Text | Annotated[list[Builtin | CustomBlock | Utterance], Field(strict=True, min_length=1)]
RecordedNarration = Literal[''] | Text | Annotated[list[Builtin | CustomBlock], Field(strict=True, min_length=1)]
_recorded = TypeAdapter(RecordedNarration)


def plain(narration: RecordedNarration) -> str:
    """Only authored text goes into excerpts; events never inject account data."""
    if isinstance(narration, str):
        return narration
    return '\n'.join(block[key] for block in narration for key in ('text', 'translation') if key in block)


def custom_names(body: RecordedNarration) -> set[str]:
    if isinstance(body, str):
        return set()
    return {block['type'] for block in body if not block['type'].startswith('narrative.')}


def _checked(state, *, settling=False):
    turn = state['turn']
    body = _recorded.validate_python(turn['narration'], context=state)
    if isinstance(body, str):
        if not body and state.get('step', 0) != 0:
            raise ValueError('仅初始节点允许空正文')
        return body
    for block in body:
        kind = block['type']
        if kind == 'narrative.Event':
            index = block['payment']
            payments = turn.get('payments', [])
            if index >= len(payments):
                raise ValueError(f'正文事件引用的本轮交易不存在：{index}')
            payment = payments[index]
            if payment['from'] == payment['to'] or state['controlled_id'] not in (payment['from'], payment['to']):
                raise ValueError('正文事件只能引用受控实体的交易')
            if 'cash' not in state['characters'][state['controlled_id']]:
                raise ValueError('受控实体没有资金，不能引用交易')
            if not settling:
                balances = turn.get('payment_balances', [])
                if len(balances) != len(payments) or type(balances[index]) is not int or balances[index] < 0:
                    raise ValueError(f'正文事件缺少有效的交易结算余额：{index}')
    return body


def validate(state) -> RecordedNarration:
    """Validate the node's own contract, never the current story's block library."""
    body = _checked(state)
    names = custom_names(body)
    turn = state['turn']
    formats = _formats.validate_python(turn.get('narrative_blocks', {}), strict=True)
    if formats.keys() != names:
        raise ValueError('自定义正文块与本轮存档契约不符')
    return body


def resolve_utterances(state, utterances):
    """Resolve against the original audience, never the room or speaker at replay time."""
    body = state['turn']['narration']
    if isinstance(body, str) or not any(b['type'] == 'narrative.Utterance' for b in body):
        return
    resolved = []
    for block in body:
        if block['type'] != 'narrative.Utterance':
            resolved.append(block)
            continue
        key = block['action']
        if key not in utterances:
            raise ValueError('正文发言必须引用本轮已执行的现场发言')
        item = utterances[key].get(state['controlled_id'])
        if item is None:
            continue
        if item.get('display_speaker') and not block.get('anonymous') and not block.get('subjective'):
            resolved.append(dict(type='narrative.Dialogue', speaker=item['display_speaker'],
                                 text=_inline(item['words'])))
        else:
            prefix = '你说' if item['precision'] == 'self' else '有人说'
            if item.get('address') and not block.get('anonymous'):
                prefix = _inline(item['address'])
            line = f"{prefix}：“{_inline(item['words'])}”" if item['words'] else '你听见了模糊的人声。'
            resolved.append(dict(type='narrative.Paragraph', text=line))
    if not resolved:
        raise ValueError('受控者未听到发言，请补充可感知的正文')
    state['turn']['narration'] = resolved


def settle(state, blocks: dict[str, Format] | None = None) -> None:
    """Pin only used formats and keep payment indices, including unrelated transactions."""
    names = custom_names(_checked(state, settling=True))
    formats = _formats.validate_python({} if blocks is None else blocks, strict=True)
    if missing := names - formats.keys():
        raise ValueError(f'未声明的自定义正文块：{min(missing)}')
    turn = state['turn']
    payments = turn.get('payments', [])
    who = state['controlled_id']
    cash = state['characters'][who].get('cash')
    balances = [None] * len(payments)
    for index in reversed(range(len(payments))):
        payment = payments[index]
        if who not in (payment['from'], payment['to']):
            continue
        if cash is None:
            raise ValueError('受控实体没有资金，不能参与交易')
        balances[index] = cash
        if who == payment['from']:
            cash += payment['amount']
        else:
            cash -= payment['amount']
    turn['narrative_blocks'] = {name: formats[name] for name in sorted(names)}
    turn['payment_balances'] = balances


def _quote(text):
    return '\n'.join('> ' + line for line in text.splitlines())


def _inline(text):
    return re.sub(r'([\\`*_\[\]<>|~])', r'\\\1', ' '.join(text.splitlines()))


def _event(state, index):
    import setting  # setting imports the turn contracts

    turn = state['turn']
    balance = turn['payment_balances'][index]
    payment = turn['payments'][index]
    direction = '支出' if payment['from'] == state['controlled_id'] else '收入'
    currency = setting.pinned_world(state).currency
    unit = ' ' + _inline(currency) if currency else ''
    reason = _inline(payment['reason'])
    return _quote(f"**{direction} {payment['amount']:,}{unit}** · {reason} · 余额 {balance:,}{unit}")


def _format(text, mode):
    if mode == 'quote':
        return _quote(text)
    if mode == 'italic':
        return f'*{text}*'
    if mode == 'bold':
        return f'**{text}**'
    return text


def _render_block(state, block, style, formats):
    kind = block['type']
    if kind == 'narrative.SceneBreak':
        return '---'
    if kind == 'narrative.Event':
        return _event(state, block['payment'])
    text = block['text']
    if kind in formats:
        return _format(text, formats[kind])
    if kind == 'narrative.Heading':
        return '### ' + text
    if kind == 'narrative.Sound':
        return f'**{text}**'
    if kind == 'narrative.Action' and style == 'script':
        return f'（{text}）'
    name = ''
    if 'speaker' in block:
        name = _inline(state['characters'][block['speaker']]['profile']['identity']['name'])
    if kind == 'narrative.Dialogue':
        translation = f"（{block['translation']}）" if 'translation' in block else ''
        if style == 'novel':
            return f'{name}：“{text}”{translation}'
        if style == 'script':
            return f'**{name}**：{text}{translation}'
        return _quote(f'**{name}**：{text}' + (f'  \n*{translation}*' if translation else ''))
    prefix = f'{name}：' if name else ''
    if kind == 'narrative.Thought':
        return f'*{prefix}{text}*'
    if kind in ('narrative.Message', 'narrative.Letter'):
        return _quote(prefix + text)
    return text


def render(state, style: Style) -> str:
    if style not in ('novel', 'script', 'dialogue'):
        raise ValueError(f'未知正文风格：{style}')
    body = validate(state)
    if isinstance(body, str):
        return body
    formats = state['turn'].get('narrative_blocks', {})
    return '\n\n'.join(_render_block(state, block, style, formats) for block in body)
