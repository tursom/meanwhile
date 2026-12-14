"""Exact, snapshot-local scales for integer quantities. No global unit inference."""

from fractions import Fraction
import re
from typing import Annotated

from pydantic import Field, model_validator

from action_contract import Strict
from type_system.registry import Qualified
from type_system.values import resolve_value


MAX = 2**63 - 1
Unit = Annotated[str, Field(pattern=r'^\S+$', max_length=48)]


def checked(value, *, positive=False):
    if type(value) is not int or not (1 if positive else 0) <= value <= MAX:
        raise ValueError('存量或转移量必须是范围内的整数')
    return value


def number(value):
    if type(value) is int:
        return Fraction(checked(value))
    if type(value) is not str or not re.fullmatch(r'(0|[1-9][0-9]{0,18})(\.[0-9]{1,18})?', value):
        raise ValueError('数量需要非负整数或精确十进制字符串')
    result = Fraction(value)
    if result > MAX:
        raise ValueError('数量超出范围')
    return result


class Ratio(Strict):
    numerator: int = Field(gt=0, le=MAX)
    denominator: int = Field(gt=0, le=MAX)


def _scale(value):
    if isinstance(value, Ratio):
        return Fraction(value.numerator, value.denominator)
    if isinstance(value, str) and re.fullmatch(r'[1-9][0-9]{0,18}/[1-9][0-9]{0,18}', value):
        n, d = value.split('/')
        return Fraction(checked(int(n)), checked(int(d)))
    scale = number(value)
    checked(scale.numerator, positive=True)
    return scale


def _format(value):
    """Return a decimal if finite, otherwise the reduced ratio. Never round."""
    d = value.denominator
    for prime in (2, 5):
        while d % prime == 0:
            d //= prime
    if d != 1:
        return str(value)
    whole, remainder = divmod(value.numerator, value.denominator)
    digits = []
    while remainder:
        digit, remainder = divmod(remainder * 10, value.denominator)
        digits.append(str(digit))
    return str(whole) + ('.' + ''.join(digits) if digits else '')


class Quantity(Strict):
    dimension: Qualified
    base_unit: Unit
    units: dict[Unit, int | str | Ratio] = Field(max_length=64)

    @model_validator(mode='after')
    def validate_scales(self):
        for unit, value in self.units.items():
            if _scale(value) != 1 and unit == self.base_unit:
                raise ValueError('基本单位倍率必须是 1')
        return self

    def scale(self, unit):
        if unit == self.base_unit:
            return Fraction(1)
        if type(unit) is not str or unit not in self.units:
            raise ValueError(f'{self.dimension} 未声明该单位')
        return _scale(self.units[unit])

    def to_ticks(self, amount, unit):
        result = number(amount) * self.scale(unit)
        if result.denominator != 1:
            raise ValueError('数量不能精确换算成整数 ticks')
        return checked(result.numerator)

    def from_ticks(self, ticks, unit):
        return _format(checked(ticks) / self.scale(unit))


def quantities(state):
    result = {}
    for name, raw in state.get('rewrites', {}).get('quantities', {}).items():
        if resolve_value(state['definitions'], name)['type'] not in ('Integer', 'Bounded'):
            raise ValueError(f'量纲需要整数值类型：{name}')
        result[name] = Quantity.model_validate(raw)
    return result


def _quantity(state, quantity):
    units = quantities(state)
    if quantity not in units:
        raise ValueError(f'未声明单位表：{quantity}')
    return units[quantity]


def to_ticks(state, quantity, amount, unit):
    return _quantity(state, quantity).to_ticks(amount, unit)


def from_ticks(state, quantity, ticks, unit):
    return _quantity(state, quantity).from_ticks(ticks, unit)
