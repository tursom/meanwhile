"""Restricted frontmatter and immutable, content-addressed prompt catalogs."""

from collections.abc import Mapping
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import re
from types import MappingProxyType


class PromptError(ValueError):
    """Stable error code and location, never request values or partial output."""

    def __init__(self, code: str, path: str):
        self.code, self.path = code, path
        super().__init__(f'{code} at {path}')


_NAME = re.compile(r'[a-z0-9_]+(?:\.[a-z0-9_]+)*')
_SLOT = re.compile(r'[a-zA-Z_][a-zA-Z0-9_]*')
_TOKEN = re.compile(r'{{(' + _SLOT.pattern + r')}}(?!})|{{|}}')
_FIELDS = {'id', 'variant', 'version', 'audience', 'slots'}


def valid_name(value, *, topic=False):
    return type(value) is str and _NAME.fullmatch(value) and (not topic or '.' in value)


@dataclass(frozen=True)
class Template:
    text: str
    version: int
    slots: tuple[str, ...]

    def fill(self, args: dict[str, str]) -> str:
        return _TOKEN.sub(lambda match: args[match[1]], self.text)


def _parse(source, path, contracts):
    if not source.startswith('---\n'):
        raise PromptError('invalid_frontmatter', path)
    header, end, body = source[4:].partition('\n---\n')
    text = body.strip('\n')
    if not end or not text.strip() or '\0' in source:
        raise PromptError('invalid_template', path)

    fields = {}
    for number, line in enumerate(header.split('\n'), 2):
        name, colon, value = line.partition(':')
        if not colon or name not in _FIELDS or name in fields:
            raise PromptError('invalid_field', f'{path}:{number}')
        fields[name] = value.strip(' \t')
    if fields.keys() != _FIELDS:
        raise PromptError('missing_field', path)
    key = fields['id'], fields['audience'], fields['variant']
    if not valid_name(key[0], topic=True) or not all(map(valid_name, key[1:])):
        raise PromptError('invalid_name', path)
    if not re.fullmatch(r'[1-9][0-9]*', fields['version']):
        raise PromptError('invalid_version', path)
    try:
        version = int(fields['version'])
    except ValueError:
        raise PromptError('invalid_version', path) from None

    raw = fields['slots']
    if not (raw.startswith('[') and raw.endswith(']')):
        raise PromptError('invalid_slots', path)
    names = raw[1:-1].strip()
    slots = tuple(s.strip() for s in names.split(',')) if names else ()
    if len(set(slots)) != len(slots) or not set(slots) <= contracts.get(key[0], {}).keys():
        raise PromptError('invalid_slots', path)
    # Unmatched delimiters yield the empty capture, never a legal slot.
    if set(_TOKEN.findall(text)) != set(slots):
        raise PromptError('invalid_placeholder', path)
    return key, Template(text, version, slots)


def _contracts(slots):
    if type(slots) is not dict:
        raise PromptError('invalid_contract', 'slots')
    result = {}
    for topic, spec in slots.items():
        if not valid_name(topic, topic=True) or type(spec) is not dict:
            raise PromptError('invalid_contract', 'slots')
        for name, kind in spec.items():
            if (type(name) is not str or not _SLOT.fullmatch(name)
                    or type(kind) is not type or kind not in (str, int, float, bool)):
                raise PromptError('invalid_contract', f'slots.{topic}')
        if spec:
            result[topic] = MappingProxyType(spec.copy())
    return MappingProxyType(result)


def _limits(max_chars, contracts):
    if max_chars is None:
        return MappingProxyType({})
    if type(max_chars) is not dict:
        raise PromptError('invalid_limit', 'max_chars')
    limits = {}
    for topic, spec in max_chars.items():
        if topic not in contracts or type(spec) is not dict:
            raise PromptError('invalid_limit', 'max_chars')
        for name, limit in spec.items():
            if name not in contracts[topic] or type(limit) is not int or limit < 0:
                raise PromptError('invalid_limit', f'max_chars.{topic}')
            limits[topic, name] = limit
    return MappingProxyType(limits)


def _files(root):
    for path in sorted(root.iterdir()):
        if path.is_symlink():
            raise PromptError('symlink', str(path))
        if path.is_dir():
            yield from _files(path)
        elif path.name.endswith('.md'):
            if not path.is_file():
                raise PromptError('invalid_file', str(path))
            yield path


@dataclass(frozen=True)
class Catalog:
    templates: Mapping[tuple[str, str, str], Template]
    slots: Mapping[str, Mapping[str, type]]
    max_chars: Mapping[tuple[str, str], int]
    digest: str

    @classmethod
    def load(cls, root: Path, slots: dict[str, dict[str, type]], *,
             max_chars: dict[str, dict[str, int]] | None = None) -> 'Catalog':
        """Optional max_chars[topic][slot] bounds the encoded scalar, before budgeting."""
        contracts = _contracts(slots)
        limits = _limits(max_chars, contracts)
        templates = {}
        try:
            for path in _files(root):
                key, template = _parse(path.read_text(encoding='utf-8'), str(path), contracts)
                if key in templates:
                    raise PromptError('duplicate_template', str(path))
                templates[key] = template
        except (OSError, UnicodeError) as error:
            raise PromptError('catalog_read', getattr(error, 'filename', None) or str(root)) from None

        # Hash the compiled content, independent of filenames and declaration order.
        templates = MappingProxyType(dict(sorted(templates.items())))
        content = [(key, t.version, t.slots, t.text) for key, t in templates.items()]
        types = {k: {s: (t.__name__, limits.get((k, s))) for s, t in spec.items()}
                 for k, spec in contracts.items()}
        data = json.dumps([content, types], sort_keys=True, separators=(',', ':'))
        return cls(templates, contracts, limits, sha256(data.encode()).hexdigest())
