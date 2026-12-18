"""Shared v2 package compiler and isolated registry entry point. No HTTP or database imports."""
import json
import re
import sys

from meanwhile.contracts import BudgetLimit, Value
from meanwhile.contracts.packaging import (
    MAX_BYTES, MAX_PACKAGES, MAX_TOTAL, Dependency, digest, fingerprint, parse_manifest, provides, serialize,
)
from meanwhile.sdk import Blueprint, compile_blueprint, field
from meanwhile_v2 import MeanwhileNativeError


# These shipped programs depend on the old runtime's built-in capabilities and
# event semantics. Accept only the exact canonical manifests, including UUIDs,
# versions and all resource definitions. Never interpret arbitrary legacy code.
LEGACY_PROGRAMS = {
    'human': '8134b204313bd7235e8e23e719aadd3c907d559a6faf94c933b75a92fb57df70',
    'life': '777e436dcf651d9aba4ab080db450688ad94013f504b893e942f25c934a30807',
}

# A named declaration carries its complete blueprint spec in data. A full
# core.Blueprint document occupies its package by itself.
SECTIONS = {
    'core.Component': 'components', 'core.Capability': 'capabilities', 'core.ScopeFacet': 'scope_facets',
    'core.Index': 'indexes', 'core.SearchIndex': 'search_indexes', 'core.ExtensionPoint': 'extension_points',
    'core.Occurrence': 'occurrences', 'core.Predicate': 'predicates', 'core.Action': 'actions',
    'core.Query': 'queries', 'core.View': 'views',
}


def summarize(manifest):
    names, tags = [], []
    title = manifest.get('name', '').strip()[:96]
    for item in manifest['resources']:
        meta = item.get('metadata', {})
        name = meta.get('name', '').strip()[:96]
        if name and len(names) < 64 and name not in names:
            names.append(name)
        if item['type'] == 'narrative.Story' and not title:
            title = name
        for tag in meta.get('tags', []):
            tag = tag.strip()
            if 0 < len(tag) <= 48 and '\n' not in tag and tag not in tags and len(tags) < 32:
                tags.append(tag)
    if any('\x00' in s for s in [title, *tags, *names]):
        raise ValueError('元数据含空字符')
    return {'title': title or manifest['id'], 'tags': tags, 'names': names}


def package_header(package):
    # Rust uses u32 API majors. Registry edges additionally bind the full
    # SemVer and UUID, including on paths through a shared dependency.
    doc = Blueprint(package['id'], int(package['version'].partition('.')[0]))
    for dep, version in sorted(package.get('requires', {}).items()):
        doc.require(dep, int(version.partition('.')[0]))
    return doc.document()


def check_inline(package, data):
    header = package_header(package)
    if (len(package['resources']) != 1 or data.get('format') != header['format']
            or serialize(data.get('pack')) != serialize(header['pack'])):
        raise ValueError(f'{package["id"]} 蓝图格式、包身份不符或包含额外资源')
    deps = data.get('requires', [])
    expected = header.get('requires', [])
    if not isinstance(deps, list) or sorted(map(serialize, deps)) != sorted(map(serialize, expected)):
        raise ValueError(f'{package["id"]} 蓝图依赖与清单不符')
    check_wire_shapes(data)


def is_pinned(package):
    expected = LEGACY_PROGRAMS.get(package['id'])
    return expected is not None and fingerprint(package) == expected


def manifest(raw):
    if not isinstance(raw, str) or len(raw.encode()) > MAX_BYTES:
        raise ValueError('清单必须是最多 2 MiB 的文本')
    return parse_manifest(raw)


def check_manifest(package):
    deps = package.get('requires', {})
    if len(deps) >= MAX_PACKAGES:
        raise ValueError('直接依赖最多 63 个')
    if any(len(k) > 64 or len(v) > 64 for k, v in [(package['id'], package['version']), *deps.items()]):
        raise ValueError('包名和版本最多 64 字符')
    ids = set(package.get('dependency_ids', {}).values())
    if package['id'] in deps or package['package_id'] in ids or len(ids) != len(deps):
        raise ValueError('不能依赖自身或重复绑定包身份')
    local_types = {r['id'] for r in package['resources'] if r['type'] == 'core.ResourceType'}
    pinned = is_pinned(package)
    for item in package['resources']:
        if 'extends' in item:
            raise ValueError(f'不支持未展开的继承：{item["id"]}')
        if len(item['resource_version']) > 64:
            raise ValueError('资源版本最多 64 字符')
        kind = item['type']
        if kind == 'core.Blueprint':
            check_inline(package, item['data'])
        elif not pinned and kind != 'core.ResourceType' and kind not in SECTIONS and kind not in local_types:
            owner = kind.partition('.')[0]
            if owner not in deps:
                raise ValueError(f'未知资源类型或未声明直接依赖：{kind}')
    return pinned


def closed_packages(root, raw, requires, dependencies):
    if not isinstance(requires, dict) or not isinstance(dependencies, dict):
        raise ValueError('需要直接依赖绑定和完整依赖闭包')
    if len(dependencies) >= MAX_PACKAGES or root['id'] in dependencies:
        raise ValueError('依赖闭包过大或包含根包')
    pins = {key: Dependency.model_validate(value, extra='forbid') for key, value in requires.items()}
    if root.get('requires', {}) != {key: pin.version for key, pin in pins.items()}:
        raise ValueError('requires 必须逐一绑定清单声明的直接依赖和版本')
    for key, pin in pins.items():
        source = dependencies.get(key)
        if not isinstance(source, str) or digest(source.encode()) != pin.sha256:
            raise ValueError(f'缺少依赖或原文摘要不符：{key}')

    # Reachability is a registry constraint. Rust checks cycles on the same
    # edges after every binding (including transitive ones) has been verified.
    packages = {root['id']: root}
    size = len(raw.encode())
    pending = [root]
    while pending:
        parent = pending.pop()
        for name in parent.get('requires', {}):
            if name not in packages:
                if name not in dependencies:
                    raise ValueError(f'缺少依赖：{name}')
                child = manifest(dependencies[name])
                size += len(dependencies[name].encode())
                if size > MAX_TOTAL:
                    raise ValueError('依赖闭包超过 16 MiB')
                packages[name] = child
                pending.append(child)
    if len(packages) != len(dependencies) + 1:
        raise ValueError('依赖闭包含未声明的包')
    return packages


def linked(package, resources, key, target=None):
    owner = key.partition('.')[0]
    if owner != package['id'] and owner not in package.get('requires', {}):
        raise ValueError(f'未声明直接依赖：{key}')
    item = resources.get(key)
    if item is None or (target is not None and item['type'] != target):
        raise ValueError(f'未知资源或类型不符：{key}')
    return item


# Legacy data declarations have a small, closed subset with a lossless wire
# representation. Objects are inert JSON. References are checked before encoding.
FIELD_TYPES = {'text': 'str', 'integer': 'int', 'boolean': 'bool', 'texts': 'list(str)',
               'object': 'str', 'objects': 'list(str)', 'ref': 'str', 'refs': 'str'}


def declaration(package, resources, item):
    data = item['data']
    if data.keys() != {'fields'} or not isinstance(data['fields'], dict):
        raise ValueError(f'不支持的资源类型声明：{item["id"]}')
    result = {}
    for key, spec in data['fields'].items():
        if (not re.fullmatch('[A-Za-z][A-Za-z0-9_]*', key)
                or not isinstance(spec, dict) or spec.keys() - {'type', 'required', 'target'}
                or not isinstance(spec.get('type'), str) or spec['type'] not in FIELD_TYPES
                or type(spec.get('required', False)) is not bool):
            raise ValueError(f'无效的字段声明：{item["id"]}.{key}')
        if 'target' in spec:
            if spec['type'] not in ('ref', 'refs') or not isinstance(spec['target'], str):
                raise ValueError(f'无效的引用类型：{key}')
            linked(package, resources, spec['target'], 'core.ResourceType')
        result[key] = field(FIELD_TYPES[spec['type']])
    return result


def instance(package, resources, item):
    schema = linked(package, resources, item['type'], 'core.ResourceType')['data']['fields']
    data = item['data']
    if data.keys() - schema.keys() or any(s.get('required') and k not in data for k, s in schema.items()):
        raise ValueError(f'{item["id"]} 含未声明字段或缺少必填字段')
    result = {}
    for key, value in data.items():
        spec = schema[key]
        kind = spec['type']
        if kind in ('object', 'refs'):
            if not isinstance(value, dict):
                raise ValueError(f'{key} 必须是对象')
            if kind == 'refs':
                for ref in value.values():
                    if not isinstance(ref, str):
                        raise ValueError(f'{key} 必须是资源引用表')
                    linked(package, resources, ref, spec.get('target'))
            value = serialize(value)
        elif kind == 'objects':
            if not isinstance(value, list) or not all(isinstance(v, dict) for v in value):
                raise ValueError(f'{key} 必须是对象列表')
            value = [serialize(v) for v in value]
        elif kind == 'ref':
            if not isinstance(value, str):
                raise ValueError(f'{key} 必须是资源引用')
            linked(package, resources, value, spec.get('target'))
        # The compiler checks exact scalar and list types via typed defaults.
        result[key] = field(FIELD_TYPES[kind], default=value)
    return result


def check_wire_shapes(doc):
    """MsgPack also accepts positional structs and numeric variants. YAML must use names."""
    pending = []
    for section in (*SECTIONS.values(), 'enums', 'extend_enums'):
        table = doc.get(section, {})
        if not isinstance(table, dict) or not all(isinstance(v, dict) for v in table.values()):
            raise ValueError(f'{section} 必须是命名声明表')
        for spec in table.values():
            if section in ('components', 'scope_facets'):
                fields = spec.get('fields', {})
                if not isinstance(fields, dict) or not all(isinstance(f, dict) for f in fields.values()):
                    raise ValueError('fields 必须是命名字段表')
            if section == 'search_indexes':
                analyzers = spec.get('analyzers', [])
                if not isinstance(analyzers, list) or not all(isinstance(a, str) for a in analyzers):
                    raise ValueError('analyzers 必须是名称列表')
            pending.append(spec)
    reactions = doc.get('reactions', [])
    if not isinstance(reactions, list):
        raise ValueError('reactions 必须是列表')
    pending.extend(reactions)
    while pending:
        spec = pending.pop()
        if not isinstance(spec, dict):
            raise ValueError('蓝图声明和语句必须是对象')
        for key in ('target', 'role', 'required_perm', 'op', 'kind', 'direction', 'reducer', 'merge', 'cycle'):
            if key in spec and not isinstance(spec[key], str):
                raise ValueError(f'{key} 必须使用名称')
        if spec.get('op') == 'yield_boundary' and spec.keys() != {'op'}:
            raise ValueError('yield_boundary 不接受参数')
        if 'budget' in spec:
            BudgetLimit.model_validate(spec['budget'])
        for key in ('max_cost', 'threshold'):
            if spec.get(key) is not None:
                Value.model_validate(spec[key])
        if 'edge_filter' in spec and not isinstance(spec['edge_filter'], dict):
            raise ValueError('edge_filter 必须是对象')
        if 'graph' in spec:
            pending.append(spec['graph'])
        if 'body' in spec:
            if not isinstance(spec['body'], list):
                raise ValueError('body 必须是语句列表')
            pending.extend(spec['body'])


def blueprint(package, resources, declarations, pinned):
    doc = package_header(package)
    for item in package['resources']:
        local = item['id'].partition('.')[2]
        kind, data = item['type'], item['data']
        if kind == 'core.Blueprint':
            return data
        if pinned:
            # Keep the verified program as data, never as executable v2 rules.
            doc.setdefault('scope_facets', {})[local] = {
                'privileged': True, 'fields': {'source': field('str', default=serialize(item))}}
        elif kind in SECTIONS:
            if kind == 'core.Action' and not data:
                # Existing catalogs use an empty Action as a named no-op.
                data = {'required_perm': 'write', 'body': []}
            doc.setdefault(SECTIONS[kind], {})[local] = data
        elif kind == 'core.ResourceType':
            doc.setdefault('components', {})[local] = {
                'target': 'node', 'fields': declarations[item['id']]}
        else:
            doc.setdefault('scope_facets', {})[local] = {
                'privileged': False, 'fields': instance(package, resources, item)}
    check_wire_shapes(doc)
    return doc


def can_isolate(item):
    kind = item['type']
    # Only named actions and scoped data can be bound to separate revisions.
    return kind == 'core.Action' or (not kind.startswith('core.') and kind not in {
        'narrative.World', 'narrative.Story', 'narrative.Views', 'narrative.Lore'})


def compile_packages(packages, *, allow_parallel=False):
    """Validate parsed manifests, including exact bindings Rust cannot see in API majors."""
    if not 1 <= len(packages) <= MAX_PACKAGES:
        raise ValueError('需要 1 至 64 个包')
    if len({p['package_id'] for p in packages.values()}) != len(packages):
        raise ValueError('包身份重复')
    resources, revisions, pinned = {}, {}, set()
    exclusive = set()
    for name, package in packages.items():
        if package['id'] != name:
            raise ValueError(f'依赖名称不符：{name}')
        if check_manifest(package):
            pinned.add(name)
        for dep, version in package.get('requires', {}).items():
            child = packages.get(dep)
            if (not child or child['version'] != version
                    or child['package_id'] != package['dependency_ids'][dep]):
                raise ValueError(f'{name} 依赖 {dep} 的版本或包身份不符')
        resources.update((item['id'], item) for item in package['resources'])
        for info in provides(package):
            uid = info['resource_id']
            version, sha = info['resource_version'], info['definition_digest']
            if not allow_parallel or info['coexistence'] != 'parallel' or not can_isolate(resources[info['id']]):
                exclusive.add(uid)
            versions = revisions.setdefault(uid, {})
            if versions.setdefault(version, sha) != sha or (len(versions) > 1 and uid in exclusive):
                raise ValueError(f'资源修订冲突：{uid}')
    # Validate all schemas first, including ones declared after their instances.
    declarations = {item['id']: declaration(package, resources, item)
                    for package in packages.values() for item in package['resources']
                    if item['type'] == 'core.ResourceType'}
    docs = [blueprint(packages[name], resources, declarations, name in pinned) for name in sorted(packages)]
    try:
        summary = compile_blueprint(docs)
    except MeanwhileNativeError as exc:
        span = exc.span
        location = f"{span['pack_id']}.{span['rule']} " if span else ''
        raise ValueError(f'{exc.code} {location}{exc.detail}') from exc
    validator = 'meanwhile_v2:' + bytes(summary.pack_digest).hex()
    if pinned:
        validator += '+pinned:' + ','.join(sorted(pinned))
    return validator


_ABSENT = object()


def validate(raw, requires=_ABSENT, dependencies=_ABSENT, kind='package'):
    root = manifest(raw)
    if kind not in ('package', 'bundle'):
        raise ValueError('未知包种类')
    if kind == 'bundle' and (not root.get('requires') or root['resources']):
        raise ValueError('整合包必须引用至少一个根包，且不能包含自己的资源')
    identity = {'id': root['id'], 'version': root['version'], 'package_id': root['package_id'],
                'dependency_ids': root.get('dependency_ids', {}), 'provides': provides(root)}
    if requires is _ABSENT and dependencies is _ABSENT:
        # Inspection discovers pins before the caller can supply a closure.
        if root.get('requires'):
            check_manifest(root)
        else:
            compile_packages({root['id']: root})
        return {**identity, 'requires': root.get('requires', {})}
    packages = closed_packages(root, raw, requires, dependencies)
    return {**identity, 'digest': fingerprint(root), 'validator': compile_packages(packages), **summarize(root)}


if __name__ == '__main__':
    if sys.platform != 'win32':
        import resource

        resource.setrlimit(resource.RLIMIT_CPU, (8, 9))
        resource.setrlimit(resource.RLIMIT_AS, (512 << 20, 512 << 20))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
    try:
        result = validate(**json.load(sys.stdin.buffer))
    except (ValueError, TypeError, RecursionError, OverflowError) as exc:
        result = {'error': str(exc)[:800].replace('\x00', '') or '清单无效'}
    print(json.dumps(result))
