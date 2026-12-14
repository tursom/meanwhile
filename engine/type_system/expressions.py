"""原生字段类型表达式。只解析语法，名称解析和写权限仍由各自的契约负责。"""

from functools import lru_cache
import re
from typing import NamedTuple

from pydantic import TypeAdapter

from .registry import Qualified


MAX_LENGTH = 512
MAX_DEPTH = 16
_NAME = re.compile(r'[^<>,\s]+')
_QUALIFIED = TypeAdapter(Qualified)


class TypeExpr(NamedTuple):
    name: str
    args: tuple[str, ...]


def parse_type(text: str) -> TypeExpr:
    """校验整棵表达式，返回外层名称和可直接交给契约解析的参数原文。"""
    if not isinstance(text, str) or not 0 < len(text) <= MAX_LENGTH:
        raise ValueError(f'类型表达式须为非空字符串且长度不能超过 {MAX_LENGTH}')
    return _parse(text)


@lru_cache(maxsize=1024)
def _parse(text: str) -> TypeExpr:
    pos = 0

    def expect(token):
        nonlocal pos
        if not text.startswith(token, pos):
            raise ValueError(f'类型表达式第 {pos + 1} 位应为 {token}')
        pos += 1

    def skip_space():
        nonlocal pos
        while pos < len(text) and text[pos].isspace():
            pos += 1

    def read(depth):
        nonlocal pos
        match = _NAME.match(text, pos)
        if not match:
            raise ValueError(f'类型表达式第 {pos + 1} 位缺少类型')
        name = match.group()
        pos = match.end()
        if name not in ('Optional', 'List', 'Map'):
            try:
                _QUALIFIED.validate_python(name, strict=True)
            except ValueError:
                raise ValueError(f'未定义类型：{name}') from None
            return TypeExpr(name, ())
        if depth >= MAX_DEPTH:
            raise ValueError('类型表达式嵌套过深')
        expect('<')
        args = []
        for i in range(2 if name == 'Map' else 1):
            if i:
                expect(',')
            # 仅 Map 的参数两端沿用旧契约的空白容忍规则。
            if name == 'Map':
                skip_space()
            start = pos
            read(depth + 1)
            args.append(text[start:pos])
            if name == 'Map':
                skip_space()
        expect('>')
        return TypeExpr(name, tuple(args))

    result = read(0)
    if pos != len(text):
        raise ValueError(f'类型表达式第 {pos + 1} 位有多余内容')
    return result


def is_optional(text: str) -> bool:
    return parse_type(text).name == 'Optional'


def unwrap_optional(text: str) -> str:
    """只解开最外层 Optional，不穿透集合或改变字段绑定范围。"""
    expr = parse_type(text)
    return expr.args[0] if expr.name == 'Optional' else text
