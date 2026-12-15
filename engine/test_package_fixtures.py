"""Deterministic v2 packages for tests, independent of the catalog under test."""

from uuid import NAMESPACE_URL, uuid5

import yaml

import resource_catalog


def manifest_for(name):
    return yaml.safe_load((resource_catalog.ROOT / name / 'package.yaml').read_text(encoding='utf-8'))


def package_uuid(key):
    return str(uuid5(NAMESPACE_URL, 'test:package:' + key))


def resource(key, kind, data, **extra):
    return {'id': key, 'resource_id': str(uuid5(NAMESPACE_URL, 'test:resource:' + key)),
            'resource_version': '1.0.0', 'type': kind, 'data': data, **extra}


def manifest(key, *resources, version='1.0.0', requires=None, builtins=(), ids=None):
    """Synthetic dependencies share stable IDs; built-ins use their actual manifest IDs."""
    identities = dict(ids or {})
    identities.update({name: manifest_for(name)['package_id'] for name in builtins})
    dependencies = {**dict.fromkeys(builtins, '1.0.0'), **(requires or {})}
    return {'format': 'meanwhile.package/2', 'id': key, 'package_id': identities.get(key, package_uuid(key)),
            'version': version, 'requires': dependencies,
            'dependency_ids': {name: identities.get(name, package_uuid(name)) for name in dependencies},
            'resources': list(resources)}
