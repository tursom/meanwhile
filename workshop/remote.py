"""Bounded client for explicitly configured registries. Never follow redirects."""

from dataclasses import dataclass, field
import http.client
import json
import os
import re
from typing import Annotated, Literal
from urllib.parse import urlencode, urlsplit

from pydantic import BaseModel, Field, ValidationError, model_validator
from typing_extensions import TypedDict

from .storage import index, scope, standalone


MAX_BYTES = 2 * 1024 * 1024
MAX_PACKAGES = 64
NAME = r'[a-z][a-z0-9_]{0,63}'
VERSION = r'(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}'
Name = Annotated[str, Field(pattern=f'^{NAME}$')]
Version = Annotated[str, Field(pattern=f'^{VERSION}$', max_length=64)]
Digest = Annotated[str, Field(pattern='^[a-f0-9]{64}$')]
UUID = Annotated[str, Field(pattern=r'^[a-f0-9]{8}(-[a-f0-9]{4}){3}-[a-f0-9]{12}$')]
Rating = Literal['general', 'teen', 'mature']


def coordinate_parts(coordinate):
    match = re.fullmatch(f'({NAME})/({NAME})@({VERSION})', coordinate)
    if not match or len(match[3]) > 64:
        raise ValueError('包坐标应为作者/包名@精确版本')
    return match.groups()


class Dependency(BaseModel, strict=True):
    namespace: Name
    version: Version
    sha256: Digest


class Provision(TypedDict):
    id: Annotated[str, Field(pattern=rf'^{NAME}\.[A-Za-z][A-Za-z0-9_]*$')]
    resource_id: UUID
    resource_version: Version
    coexistence: Literal['parallel', 'singleton']
    definition_digest: Digest


class PackagePin(Dependency):
    format: Literal['meanwhile.release/2']
    id: Name
    package_id: UUID
    provides: list[Provision]
    kind: Literal['package', 'bundle'] = 'package'
    size: int = Field(gt=0, le=MAX_BYTES)
    digest: Digest
    release_digest: Digest | None = Field(default=None, exclude_if=lambda value: value is None)
    requires: dict[Name, Dependency] = Field(max_length=MAX_PACKAGES)

    @model_validator(mode='after')
    def check_provides(self):
        names, ids = set(), set()
        for item in self.provides:
            name = item['id']
            if not name.startswith(self.id + '.') or name in names or item['resource_id'] in ids:
                raise ValueError('提供的资源 ID 重复或不属于该包')
            names.add(name)
            ids.add(item['resource_id'])
        return self


class Release(PackagePin):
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


class RegistryError(Exception):
    pass


@dataclass(frozen=True)
class Registry:
    url: str
    token: str = field(default='', repr=False)
    managed: bool = False

    @staticmethod
    def base_url(value):
        url = value.rstrip('/')
        try:
            parts = urlsplit(url)
            if (not parts.hostname or parts.username is not None or '?' in url or '#' in url
                    or parts.port == 0 or not url.isascii() or '\\' in url
                    or any(ord(c) <= 32 or ord(c) == 127 for c in url)
                    or not (parts.scheme == 'https' or parts.scheme == 'http'
                            and parts.hostname in ('localhost', '127.0.0.1', '::1'))):
                raise ValueError
        except ValueError:
            raise ValueError('请填写不含凭据、查询参数和片段的 HTTPS 基址，仅回环地址允许 HTTP') from None
        return url

    @classmethod
    def environment(cls):
        if scope() is not None:
            return {}
        try:
            values = json.loads(os.getenv('STORY_REGISTRIES', '{}'))
            if not isinstance(values, dict):
                raise ValueError
            sources = {}
            for name, value in values.items():
                if not re.fullmatch(NAME, name) or not isinstance(value, str):
                    raise ValueError
                sources[name] = cls(cls.base_url(value), os.getenv('STORY_REGISTRY_TOKEN_' + name.upper(), ''))
            return sources
        except ValueError:
            raise ValueError('STORY_REGISTRIES 应为 {"源别名":"HTTPS 地址"}，仅回环地址允许 HTTP') from None

    @classmethod
    def sources(cls, db=None):
        if scope() is not None:
            return {}
        if db is None:
            with index() as connection:
                return cls.sources(connection)
        sources = cls.environment()
        for name, url in db.execute('SELECT name, url FROM registry_sources ORDER BY rowid'):
            # Only operator-configured addresses may receive environment credentials.
            if name not in sources:
                sources[name] = cls(cls.base_url(url), managed=True)
        return sources

    def request(self, path, body=None, *, binary=False):
        standalone()
        parts = urlsplit(self.url)
        connection = http.client.HTTPSConnection if parts.scheme == 'https' else http.client.HTTPConnection
        conn = connection(parts.hostname, parts.port, timeout=12)
        headers = {'Accept': '*/*' if binary else 'application/json'}
        if self.token:
            headers['Authorization'] = 'Bearer ' + self.token
        data = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode()
            headers['Content-Type'] = 'application/json'
        try:
            conn.request('GET' if data is None else 'POST', parts.path + '/v1' + path, data, headers)
            response = conn.getresponse()
            raw = response.read(MAX_BYTES + 1)
            if len(raw) > MAX_BYTES:
                raise RegistryError('资源源响应过大')
            if not 200 <= response.status < 300:
                detail = ''
                if response.getheader('content-type', '').startswith('application/json'):
                    error = json.loads(raw)
                    if isinstance(error, dict) and isinstance(error.get('detail'), str):
                        detail = error['detail'][:300]
                raise RegistryError(f'资源源返回 HTTP {response.status} {detail}'.strip())
            if binary:
                return raw
            obj = json.loads(raw)
            if not isinstance(obj, dict):
                raise RegistryError('资源源响应格式错误')
            return obj
        except (OSError, http.client.HTTPException, ValueError, RecursionError) as exc:
            raise RegistryError('资源源连接失败或响应无效') from exc
        finally:
            conn.close()

    def identity(self):
        info = self.request('/info')
        if info.get('protocol') != 'workshop.release/1':
            raise RegistryError('不支持该资源站的发布协议')
        site = info.get('site_id')
        if not isinstance(site, str) or not 0 < len(site) <= 128:
            raise RegistryError('缺少站点标识')
        return {'site_id': site, 'url': self.url}

    def _page(self, params):
        page = self.request('/packages?' + urlencode(params))
        if not isinstance(page.get('items'), list):
            raise RegistryError('搜索结果格式错误')
        try:
            packages = [Release.model_validate(item) for item in page['items']
                        if isinstance(item, dict) and item.get('installable') is True
                        and item.get('status', 'published') == 'published']
        except ValidationError as exc:
            raise RegistryError('搜索结果包含无效版本') from exc
        return packages, page.get('next_cursor')

    def search(self, q, cursor):
        params = {'q': q}
        if cursor:
            params['cursor'] = cursor
        packages, cursor = self._page(params)
        return {'items': [p.model_dump() for p in packages], 'next_cursor': cursor}

    def latest(self, coordinate):
        namespace, name, current = coordinate_parts(coordinate)
        # Version order is global; only the first page is needed, even with a next_cursor.
        packages, _ = self._page({'namespace': namespace, 'id': name, 'sort': 'version'})
        versions = [current]
        versions.extend(p.version for p in packages if (p.namespace, p.id) == (namespace, name))
        return max(versions, key=lambda v: tuple(map(int, v.split('.'))))

    def release(self, coordinate):
        namespace, name, version = coordinate_parts(coordinate)
        obj = self.request(f'/packages/{namespace}/{name}/versions/{version}')
        if obj.get('installable') is not True or obj.get('status') != 'published':
            raise RegistryError(f'{coordinate} 已下架或不可安装')
        try:
            release = Release.model_validate(obj)
        except ValidationError as exc:
            raise RegistryError('版本元数据格式错误') from exc
        if release.coordinate != coordinate:
            raise RegistryError('版本坐标与请求不一致')
        return release
