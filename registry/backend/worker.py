"""One isolated process per validation. Protocol: JSON over stdin/stdout."""
import ctypes as c
import errno
import hashlib
import json
import resource
import sys
from pathlib import Path


def restrict():
    resource.setrlimit(resource.RLIMIT_CPU, (8, 9))
    resource.setrlimit(resource.RLIMIT_AS, (512 << 20, 512 << 20))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
    # Linux libseccomp; fail closed if the runtime cannot install the filter.
    lib = c.CDLL('libseccomp.so.2')
    lib.seccomp_init.restype = c.c_void_p
    ctx = c.c_void_p(lib.seccomp_init(0x7fff0000))  # SCMP_ACT_ALLOW
    if not ctx:
        raise RuntimeError('seccomp_init')
    for syscall in (b'socket', b'socketpair', b'connect', b'io_uring_setup', b'execve',
                    b'execveat', b'clone', b'clone3', b'ptrace', b'process_vm_readv'):
        number = lib.seccomp_syscall_resolve_name(syscall)
        if number == -1 or lib.seccomp_rule_add(ctx, 0x50000 | errno.EPERM, number, 0):
            raise RuntimeError('seccomp_rule_add')
    if lib.seccomp_load(ctx):
        raise RuntimeError('seccomp_load')
    lib.seccomp_release(ctx)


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


def validate(catalog, raw, requires=None, dependencies=None, kind='package'):
    from meanwhile.contracts.packaging import MAX_PACKAGES, parse_manifest, provides

    root = parse_manifest(raw)
    name, version = root['id'], root['version']
    if len(root.get('requires', {})) >= MAX_PACKAGES:
        raise ValueError('直接依赖最多 63 个')
    if len(name) > 64 or len(version) > 64 or any(
            len(k) > 64 or len(v) > 64 for k, v in root.get('requires', {}).items()):
        raise ValueError('包名和版本最多 64 字符')
    identity = {'id': name, 'version': version, 'package_id': root['package_id'],
                'dependency_ids': root.get('dependency_ids', {}), 'provides': provides(root)}
    if requires is None:
        return {**identity, 'requires': root.get('requires', {})}
    if root.get('requires', {}) != {k: v['version'] for k, v in requires.items()}:
        raise ValueError('requires 必须逐一绑定清单声明的直接依赖和版本')
    if name in dependencies:
        raise ValueError(f'循环依赖或同名包冲突：{name}')
    if kind == 'bundle' and (not requires or root['resources']):
        raise ValueError('整合包必须引用至少一个根包，且不能包含自己的资源')
    manifests = {key: parse_manifest(value) for key, value in dependencies.items()}
    manifests[name] = root
    compiled = catalog.load_closed(manifests)
    return {**identity, 'digest': compiled['packages'][name]['digest'],
            'validator': 'resource_catalog:' + hashlib.sha256(Path(catalog.__file__).read_bytes()).hexdigest(),
            **summarize(root)}


if __name__ == '__main__':
    restrict()
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'engine'))
    import resource_catalog

    try:
        result = validate(resource_catalog, **json.load(sys.stdin.buffer))
    except (ValueError, TypeError, RecursionError, OverflowError) as exc:
        result = {'error': str(exc)[:800].replace('\x00', '') or '清单无效'}
    print(json.dumps(result))
