"""Portable package, release and detached Ed25519 contracts. No host or registry state."""

import base64
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import re
import time
from typing import Annotated, Literal, NotRequired, TypedDict
from uuid import UUID

from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import load_pem_private_key
from pydantic import BaseModel, Field, JsonValue, TypeAdapter, model_validator
import yaml


MAX_BYTES = 2 * 1024 * 1024
MAX_PACKAGES = 64
MAX_TOTAL = 16 * 1024 * 1024
PACKAGE_FORMAT = 'meanwhile.package/2'
RELEASE_FORMAT = 'meanwhile.release/2'
NAME = r'[a-z][a-z0-9_]{0,63}'
UUID_PATTERN = r'[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}'
HASH = r'[a-f0-9]{64}'
VERSION = r'(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}'
Name = Annotated[str, Field(pattern=f'^{NAME}$')]
Version = Annotated[str, Field(pattern=f'^{VERSION}$', max_length=64)]
Digest = Annotated[str, Field(pattern=f'^{HASH}$')]
PermanentId = Annotated[str, Field(pattern=f'^{UUID_PATTERN}$')]
Rating = Literal['general', 'teen', 'mature']


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def serialize(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def release_digest(document, requires: dict[str, str]) -> str:
    """Bind raw bytes and child release hashes, independent of mirrors and review state."""
    identity = {k: document[k] for k in ('format', 'package_id', 'version', 'provides', 'size', 'sha256', 'license')}
    identity['requires'] = requires
    return digest(serialize(identity).encode())


class Metadata(TypedDict, total=False):
    name: str
    description: str
    tags: list[str]


# Local manifests need not fit the registry's 64-character coordinate limits.
PackageId = Annotated[str, Field(pattern=r'^[a-z][a-z0-9_]*$')]
ResourceId = Annotated[str, Field(pattern=r'^[a-z][a-z0-9_]*\.[A-Za-z][A-Za-z0-9_]*$')]
ResourceVersion = Annotated[str, Field(pattern=f'^{VERSION}$')]


class Resource(TypedDict):
    id: ResourceId
    resource_id: PermanentId
    resource_version: ResourceVersion
    coexistence: NotRequired[Literal['parallel', 'singleton']]
    accepts: NotRequired[Annotated[list[ResourceVersion], Field(max_length=64)]]
    type: ResourceId
    metadata: NotRequired[Metadata]
    extends: NotRequired[ResourceId]
    data: dict[str, JsonValue]


class PackageManifest(TypedDict):
    format: Literal[PACKAGE_FORMAT]
    package_id: PermanentId
    id: PackageId
    name: NotRequired[Annotated[str, Field(min_length=1, max_length=64)]]
    version: ResourceVersion
    requires: NotRequired[dict[PackageId, ResourceVersion]]
    dependency_ids: NotRequired[dict[PackageId, PermanentId]]
    resources: list[Resource]


_MANIFEST = TypeAdapter(PackageManifest)


class ManifestLoader(yaml.SafeLoader):
    """Only JSON trees. In particular, reject aliases before expansion."""

    def compose_node(self, parent, index):
        event = self.peek_event()
        if isinstance(event, yaml.AliasEvent) or getattr(event, 'tag', None) is not None:
            raise ValueError('资源清单不支持 YAML 别名或显式标签')
        node = super().compose_node(parent, index)
        if node.tag in ('tag:yaml.org,2002:merge', 'tag:yaml.org,2002:timestamp'):
            raise ValueError(f'第 {node.start_mark.line + 1} 行：请将合并键或日期作为带引号的字符串')
        return node

    def construct_mapping(self, node, deep=False):
        result = {}
        for key, value in node.value:
            name = self.construct_object(key, deep=deep)
            if not isinstance(name, str) or name in result:
                raise ValueError(f'第 {key.start_mark.line + 1} 行：键必须是字符串且不能重复：{name!r}')
            result[name] = self.construct_object(value, deep=deep)
        return result


def _check_resources(package, resources):
    names, identities = set(), set()
    for item in resources:
        if (not item['id'].startswith(package + '.') or item['id'] in names
                or item['resource_id'] in identities):
            raise ValueError(f"{package} 资源 ID 越界或重复：{item['id']}")
        names.add(item['id'])
        identities.add(item['resource_id'])


def parse_manifest(raw: str) -> PackageManifest:
    try:
        data = yaml.load(raw, Loader=ManifestLoader)
        if not isinstance(data, dict) or data.get('format') != PACKAGE_FORMAT:
            raise ValueError(f'需要 {PACKAGE_FORMAT} 清单，请先升级旧格式')
        manifest = _MANIFEST.validate_python(data, strict=True, extra='forbid')
        name, deps = manifest['id'], manifest.get('requires', {})
        for key in (name, *deps):
            if key == 'core' or (os.name == 'nt' and os.path.isreserved(key)):
                raise ValueError(f'非法或保留的资源包名：{key!r}')
        if re.fullmatch(r'p[a-z2-7]{26}', name):
            encoded = base64.b32encode(UUID(manifest['package_id']).bytes).decode('ascii').lower().rstrip('=')
            if name != 'p' + encoded:
                raise ValueError(f'{name} 与 package_id 不匹配')
        if deps.keys() != manifest.get('dependency_ids', {}).keys():
            raise ValueError(f'{name} 的 dependency_ids 必须逐一绑定 requires 中的依赖')
        _check_resources(name, manifest['resources'])
        serialize(manifest).encode('utf-8')
        return manifest
    except (yaml.YAMLError, RecursionError, OverflowError) as exc:
        raise ValueError('资源包清单格式错误或嵌套过深') from exc


class Dependency(BaseModel, strict=True):
    namespace: Name
    version: Version
    sha256: Digest


class Provision(TypedDict):
    id: Annotated[str, Field(pattern=rf'^{NAME}\.[A-Za-z][A-Za-z0-9_]*$')]
    resource_id: PermanentId
    resource_version: Version
    coexistence: Literal['parallel', 'singleton']
    definition_digest: Digest


def provides(manifest: PackageManifest) -> list[Provision]:
    result = []
    for item in sorted(manifest['resources'], key=lambda x: x['id']):
        definition = {key: item[key] for key in ('type', 'extends', 'data') if key in item}
        definition['coexistence'] = item.get('coexistence', 'singleton')
        result.append(dict(id=item['id'], resource_id=item['resource_id'], resource_version=item['resource_version'],
                           coexistence=definition['coexistence'], definition_digest=digest(serialize(definition).encode())))
    return result


class PackagePin(Dependency):
    format: Literal[RELEASE_FORMAT]
    id: Name
    package_id: PermanentId
    provides: list[Provision]
    kind: Literal['package', 'bundle'] = 'package'
    size: int = Field(gt=0, le=MAX_BYTES)
    digest: Digest
    release_digest: Digest | None = Field(default=None, exclude_if=lambda value: value is None)
    requires: dict[Name, Dependency] = Field(max_length=MAX_PACKAGES)

    @model_validator(mode='after')
    def check_provides(self):
        _check_resources(self.id, self.provides)
        return self


class ReleaseDescriptor(PackagePin):
    attestations: list[dict] = Field(default_factory=list, max_length=128, exclude_if=lambda v: not v)
    license: str = Field(max_length=256)
    rating: Rating
    description: str = Field(max_length=8192)

    @property
    def coordinate(self):
        return f'{self.namespace}/{self.id}@{self.version}'

    @property
    def path(self):
        return f'/packages/{self.namespace}/{self.id}/versions/{self.version}'


class Attestation(TypedDict):
    statement: dict
    signature: str
    cosignatures: NotRequired[list[str]]


FORMAT = 'meanwhile.attestation/1'
DOMAIN = (FORMAT + '\0').encode()
COMMON = {'format', 'type', 'issuer', 'key_id', 'issued_at', 'expires_at'}
EVENTS = {'rotation': {'new_key'}, 'recovery': {'new_key'}, 'recovery_policy': {'keys', 'threshold'},
          'delegation': {'delegate', 'package_id', 'until'}, 'revocation': {'target'}}
BOUND = {'release': {'subject'}, 'authorship': {'subject'}, 'content_review': {'subject', 'policy', 'result'}}


def _check(ok, message='声明字段不符合签名协议'):
    if not ok:
        raise ValueError(message)


def _canonical(data):
    try:
        return serialize(data).encode()
    except (TypeError, UnicodeError, RecursionError) as exc:
        raise ValueError('不可编码的签名数据') from exc


def fingerprint(data):
    return digest(_canonical(data))


def _encode(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b'=').decode('ascii')


def _decode(value, size):
    _check(type(value) is str and len(value) == (size * 8 + 5) // 6 and re.fullmatch('[A-Za-z0-9_-]+', value),
           '公钥或签名编码无效')
    raw = base64.urlsafe_b64decode(value + '==')
    _check(len(raw) == size and _encode(raw) == value, '公钥或签名编码不规范')
    return raw


def _public(value):
    _check(type(value) is str and value.startswith('ed25519:'), '需要 Ed25519 公钥标识')
    raw = _decode(value[8:], 32)
    y = int.from_bytes(raw, 'little') & ((1 << 255) - 1)
    _check(1 < y < (1 << 255) - 20, '无效公钥')
    return Ed25519PublicKey.from_public_bytes(raw)


def key_id(key):
    public = key.public_key() if isinstance(key, Ed25519PrivateKey) else key
    _check(isinstance(public, Ed25519PublicKey), '需要 Ed25519 密钥')
    return 'ed25519:' + _encode(public.public_bytes_raw())


def load_key(path, password: bytes):
    _check(type(password) is bytes and password, '私钥需要非空口令')
    try:
        raw = Path(path).read_bytes()
        _check(raw.startswith(b'-----BEGIN ENCRYPTED PRIVATE KEY-----') and len(raw) <= 8192)
        key = load_pem_private_key(raw, password)
        _check(isinstance(key, Ed25519PrivateKey))
        return key
    except (OSError, ValueError, TypeError, UnsupportedAlgorithm) as exc:
        raise ValueError('不能打开加密的 Ed25519 私钥，请核对文件和口令') from exc


def _match(pattern, value):
    return type(value) is str and re.fullmatch(pattern, value)


def subject(doc):
    _check(isinstance(doc, dict) and _match(UUID_PATTERN, doc.get('package_id')) and _match(VERSION, doc.get('version'))
           and _match(HASH, doc.get('release_digest')), '声明需要明确的包、版本与发行摘要')
    return {k: doc[k] for k in ('package_id', 'version', 'release_digest')}


def _schema(s):
    _check(type(s) is dict and s.get('format') == FORMAT and COMMON <= s.keys())
    kind = s['type']
    _check(type(kind) is str and (kind in EVENTS or kind in BOUND))
    for k in ('issuer', 'key_id'):
        _public(s[k])
    start, end = s['issued_at'], s['expires_at']
    _check(type(start) is int and 0 <= start <= int(time.time()) + 60, '签发时间无效或在未来')
    _check(end is None or (type(end) is int and start < end < 2**53), '声明有效期无效')
    if kind in BOUND:
        _check(s.keys() == COMMON | BOUND[kind] and s['subject'] == subject(s['subject']))
        if kind == 'content_review':
            policy = s['policy']
            _check(s['result'] in ('approved', 'rejected') and type(policy) is dict
                   and policy.keys() == {'id', 'jurisdiction', 'version'}
                   and all(type(v) is str and 0 < len(v) <= 128 for v in policy.values()))
        return
    if kind == 'revocation':
        _check(_match(HASH, s.get('target')) and end is None)
        if 'sequence' not in s:
            _check(s.keys() == COMMON | {'target'} and s['key_id'] == s['issuer'])
            return
    _check(s.keys() == COMMON | EVENTS[kind] | {'sequence', 'previous', 'cosigners'} and end is None)
    _check(type(s['sequence']) is int and 1 <= s['sequence'] <= 128 and _match(HASH, s['previous']))
    peers = s['cosigners']
    _check(type(peers) is list and len(peers) <= 16)
    for peer in peers:
        _public(peer)
    _check(len(set(peers)) == len(peers) and s['key_id'] not in peers)
    if kind in ('rotation', 'recovery'):
        _public(s['new_key'])
        _check(s['new_key'] in peers, '新密钥必须共同签名')
    else:
        _check(not peers)
    if kind == 'recovery_policy':
        keys = s['keys']
        _check(type(keys) is list and type(s['threshold']) is int and 1 <= s['threshold'] <= len(keys) <= 16)
        for key in keys:
            _public(key)
        _check(len(keys) == len(set(keys)) and s['key_id'] not in keys, '恢复密钥必须相互独立')
    if kind == 'delegation':
        _public(s['delegate'])
        _check(s['delegate'] != s['key_id'] and _match(UUID_PATTERN, s['package_id'])
               and type(s['until']) is int and start < s['until'] < 2**53)


def _sign(keys, statement):
    _schema(statement)
    message = DOMAIN + _canonical(statement)
    envelope = {'statement': statement, 'signature': _encode(keys[0].sign(message))}
    if len(keys) > 1:
        envelope['cosignatures'] = [_encode(k.sign(message)) for k in keys[1:]]
    return envelope


def issue(key, kind, payload, *, issuer=None, issued_at=None, expires_at=None) -> Attestation:
    _check(type(payload) is dict and not COMMON.intersection(payload) and 'sequence' not in payload)
    name = key_id(key)
    return _sign([key], dict(format=FORMAT, type=kind, issuer=issuer or name, key_id=name,
                             issued_at=int(time.time()) if issued_at is None else issued_at,
                             expires_at=expires_at, **payload))


def verify(envelope: Attestation):
    _check(type(envelope) is dict and 'statement' in envelope)
    s = envelope['statement']
    _schema(s)
    peers = s.get('cosigners', [])
    _check(envelope.keys() == {'statement', 'signature'} | ({'cosignatures'} if peers else set()))
    signatures = envelope.get('cosignatures', [])
    _check(type(signatures) is list and len(signatures) == len(peers))
    message = DOMAIN + _canonical(s)
    try:
        for name, signature in zip([s['key_id'], *peers], [envelope['signature'], *signatures], strict=True):
            _public(name).verify(_decode(signature, 64), message)
    except InvalidSignature as exc:
        raise ValueError('Ed25519 签名无效') from exc
    return s


@dataclass
class Authority:
    master: str
    chain: list = field(default_factory=list)
    delegates: dict = field(default_factory=dict)
    revoked: set = field(default_factory=set)
    recovery_keys: set = field(default_factory=set)
    threshold: int = 0
    retired: set = field(default_factory=set)

    def authorized(self, statement, now):
        signer = statement['key_id']
        if signer == self.master:
            return True
        if statement['type'] != 'release':
            return False
        return any(d['delegate'] == signer and d['package_id'] == statement['subject']['package_id']
                   and d['issued_at'] <= statement['issued_at'] and now < d['until'] and key not in self.revoked
                   for key, d in self.delegates.items())


def authority(issuer, history):
    """Replay one complete, explicitly ordered history from the initial public key."""
    _public(issuer)
    state = Authority(issuer)
    for envelope in history:
        s = verify(envelope)
        previous = state.chain[-1] if state.chain else fingerprint({'issuer': issuer})
        _check(s['issuer'] == issuer and s.get('sequence') == len(state.chain) + 1 and s['previous'] == previous,
               '授权历史不连续或存在分叉')
        kind = s['type']
        if kind == 'recovery':
            signers = {s['key_id'], *s['cosigners']} - {s['new_key']}
            _check(state.threshold and len(signers) >= state.threshold and signers <= state.recovery_keys,
                   '未设置有效的恢复策略或恢复签名不足')
        else:
            _check(s['key_id'] == state.master, '操作并非当前主密钥签署')
        mark = fingerprint(envelope)
        if kind in ('rotation', 'recovery'):
            _check(kind == 'recovery' or s['cosigners'] == [s['new_key']])
            state.retired.add(state.master)
            _check(s['new_key'] not in state.retired | state.recovery_keys, '不可重新启用已退役或恢复专用的密钥')
            state.master = s['new_key']
            state.delegates.clear()
            if kind == 'recovery':
                state.threshold = 0
                state.recovery_keys.clear()
        elif kind == 'recovery_policy':
            state.recovery_keys = set(s['keys'])
            _check(not state.retired.intersection(state.recovery_keys))
            state.threshold = s['threshold']
        elif kind == 'delegation':
            _check(s['delegate'] not in state.retired | state.recovery_keys, '不可授权已退役或恢复专用的密钥')
            state.delegates[mark] = s
        elif kind == 'revocation':
            state.revoked.add(s['target'])
        state.chain.append(mark)
    return state


def transition(history, keys, kind, payload):
    _check(type(history) is list and keys and kind in EVENTS and type(payload) is dict and payload.keys() == EVENTS[kind])
    issuer = verify(history[0])['issuer'] if history else key_id(keys[0])
    previous = fingerprint(history[-1]) if history else fingerprint({'issuer': issuer})
    statement = dict(format=FORMAT, type=kind, issuer=issuer, key_id=key_id(keys[0]), issued_at=int(time.time()),
                     expires_at=None, sequence=len(history) + 1, previous=previous,
                     cosigners=[key_id(k) for k in keys[1:]], **payload)
    result = [*history, _sign(keys, statement)]
    authority(issuer, result)
    return result


def validate(envelopes, doc):
    _check(type(envelopes) is list and len(envelopes) <= 128 and len(_canonical(envelopes)) <= 256 * 1024,
           '声明最多 128 项、256 KiB')
    checked, histories = [], {}
    for envelope in envelopes:
        statement = verify(envelope)
        if 'subject' in statement:
            _check(statement['subject'] == subject(doc), '声明目标与发行物不符')
        if 'sequence' in statement:
            histories.setdefault(statement['issuer'], []).append(envelope)
        checked.append(statement)
    for issuer, history in histories.items():
        authority(issuer, history)
    return checked
