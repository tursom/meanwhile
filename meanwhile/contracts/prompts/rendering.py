"""Validate the entire request before selecting any template."""

from collections.abc import Iterator
from dataclasses import dataclass
import json
import re

from .catalog import Catalog, PromptError, valid_name


_BLOCK = {'key', 'id', 'variants', 'required', 'args'}
_REQUEST = {'audience', 'blocks'}
_UNSAFE = re.compile(r'[\x00-\x1f\x7f-\x9f\ud800-\udfff\u2028\u2029]')


def _encode(catalog, topic, args, path):
    spec = catalog.slots.get(topic, {})
    if type(args) is not dict or args.keys() != spec.keys():
        raise PromptError('invalid_args', path)
    values = {}
    for name, kind in spec.items():
        value = args[name]
        if type(value) is not kind or (kind is str and _UNSAFE.search(value)):
            raise PromptError('invalid_arg', f'{path}.{name}')
        try:
            values[name] = value if kind is str else json.dumps(value, allow_nan=False)
        except ValueError:
            raise PromptError('invalid_arg', f'{path}.{name}') from None
        limit = catalog.max_chars.get((topic, name))
        if limit is not None and len(values[name]) > limit:
            raise PromptError('arg_too_long', f'{path}.{name}')
    return values


def _validate(catalog, request):
    if (type(request) is not dict or request.keys() not in (_REQUEST, _REQUEST | {'budget_chars'})
            or not valid_name(request['audience']) or type(request['blocks']) is not list):
        raise PromptError('invalid_request', 'request')
    budget = request.get('budget_chars', 0)
    if type(budget) is not int or budget < 0:
        raise PromptError('invalid_budget', 'budget_chars')

    keys = set()
    values = []
    for i, block in enumerate(request['blocks']):
        path = f'blocks[{i}]'
        if (type(block) is not dict or block.keys() != _BLOCK or type(block['required']) is not bool
                or not valid_name(block['id'], topic=True)):
            raise PromptError('invalid_block', path)
        key, variants = block['key'], block['variants']
        if type(key) is not str or not key.strip() or _UNSAFE.search(key) or key in keys:
            raise PromptError('invalid_key', path + '.key')
        keys.add(key)
        if type(variants) is not list or not variants or not all(map(valid_name, variants)):
            raise PromptError('invalid_variants', path + '.variants')
        values.append(_encode(catalog, block['id'], block['args'], path + '.args'))
    return values


def _candidates(catalog, audience, block, args):
    for variant in block['variants']:
        template = catalog.templates.get((block['id'], audience, variant))
        if template is not None:
            yield variant, template.version, template.fill(args)


@dataclass
class _Choice:
    block: dict
    remaining: Iterator[tuple[str, int, str]]
    variant: str = ''
    version: int = 0
    text: str | None = None
    reason: str = 'missing_optional'

    @property
    def chars(self):
        return len(self.text or '')

    def trace(self):
        row = dict(key=self.block['key'], reason=self.reason, chars=self.chars)
        if self.variant:
            row.update(variant=self.variant, version=self.version)
        return row


def render(catalog: Catalog, request: dict, explain: bool = False) -> dict:
    """Render in request order. Trace counts only characters actually delivered."""
    values = _validate(catalog, request)
    audience = request['audience']
    choices = []
    for i, (block, args) in enumerate(zip(request['blocks'], values)):
        choice = _Choice(block, _candidates(catalog, audience, block, args))
        choices.append(choice)
        first = next(choice.remaining, None)
        if first is None:
            if block['required']:
                raise PromptError('missing_template', f'blocks[{i}]')
            continue
        choice.variant, choice.version, choice.text = first
        choice.reason = 'selected' if choice.variant == block['variants'][0] else 'fallback'

    total = sum(c.chars for c in choices)
    budget = request.get('budget_chars', total)
    for choice in reversed(choices):
        if total <= budget:
            break
        for variant, version, text in choice.remaining:
            if len(text) < choice.chars:
                total += len(text) - choice.chars
                choice.variant, choice.version, choice.text = variant, version, text
                choice.reason = 'shortened'
                if total <= budget:
                    break
    for choice in reversed(choices):
        if total <= budget:
            break
        if choice.text is not None and not choice.block['required']:
            total -= choice.chars
            choice.text, choice.reason = None, 'omitted_budget'

    blocks = [dict(key=c.block['key'], id=c.block['id'], variant=c.variant,
                   version=c.version, text=c.text) for c in choices if c.text is not None]
    result = dict(blocks=blocks, over_budget=total > budget)
    if explain:
        result['trace'] = [c.trace() for c in choices]
    return result
