"""Publish, sign, install and run a synthetic blueprint set on two disposable servers."""
import argparse
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from meanwhile.contracts.packaging import fingerprint, issue, key_id, provides, serialize, subject
from meanwhile.sdk import Blueprint, statement
from meanwhile.server.testing import ephemeral_server, serve
from workshop import trust
from workshop.blueprints import inspect_profile, stage_profile
from workshop.manager import database
from workshop.locks import registry


def packages():
    result = {}
    for name in ('base', 'places', 'objects', 'residents', 'village'):
        doc = Blueprint(name)
        if result:
            parent = next(reversed(result))
            doc.require(parent)
        if name == 'village':
            doc.view('Read', params={'n': 'int'}, body=[statement('project', fields={'answer': 'n + 1'})])
        result[name] = dict(format='meanwhile.package/2', id=name, version='1.0.0', package_id=str(uuid4()),
                            requires={parent: '1.0.0'} if result else {},
                            dependency_ids={parent: result[parent]['package_id']} if result else {},
                            resources=[dict(id=name + '.Blueprint', resource_id=str(uuid4()),
                                            resource_version='1.0.0', type='core.Blueprint', data=doc.document())])
    return result


def install(manager):
    manifests = packages()
    sources = {k: serialize(v) for k, v in manifests.items()}
    revision = fingerprint(sources)
    author = Ed25519PrivateKey.generate()
    kwargs = dict(source='demo', namespace='demo', license='MIT', rating='general', description='Smoke test')
    for name in sources:
        draft = manager.preview_publish(sources, revision, id=name, bindings={}, **kwargs)
        proof = issue(author, 'release', {'subject': subject(draft['release'])})
        signed = manager.attach(draft['plan_id'], [proof])
        assert signed['security']['status'] == 'untrusted'
        result = manager.publish(signed['plan_id'], lambda: (sources, revision))
        assert result['status'] == 'published'
        assert result['release']['release_digest'] == draft['release']['release_digest']
    plan = manager.plan('install', 'sample', source='demo', roots=['demo/village@1.0.0'])
    assert len(plan['packages']) == len(sources)
    for entry in plan['packages']:
        assert entry['security']['status'] == 'untrusted'
        assert entry['security']['signers'][0]['issuer'] == key_id(author)
        assert trust.pin(manager, entry['package_id'], key_id(author), 'temporary test signer')['status'] == 'trusted'
    lock = manager.apply(plan['plan_id'])['lock_id']
    document = manager.export('sample', lock)
    assert document['format'] == 'meanwhile.lock/2'
    for pin in document['packages']:
        original = manifests[pin['id']]
        assert pin['package_id'] == original['package_id'] and pin['provides'] == provides(original)
    assert not manager.updates('sample', lock)['items']
    imported = manager.preview_import('reimport', document)
    assert all(p['cached'] and p['security']['status'] == 'trusted' for p in imported['packages'])
    manager.apply(imported['plan_id'])
    bundle = manager.preview_bundle(profile_id='sample', lock_id=lock, id='pine', version='1.0.0', **kwargs)
    assert manager.publish(bundle['plan_id'], None)['release']['kind'] == 'bundle'
    plan = manager.plan('install', 'bundle', source='demo', roots=['demo/pine@1.0.0'])
    receipt = manager.apply(plan['plan_id'])
    return receipt['lock_id']


def smoke(keep):
    from registry.backend.main import app
    with serve(app) as url, ephemeral_server() as host:
        os.environ.update(STORY_REGISTRIES=json.dumps({'demo': url}), STORY_REGISTRY_TOKEN_DEMO=os.environ['REGISTRY_ADMIN_TOKEN'])
        path = '/api/v2/library/packs'
        revision = host.call(path, token='manage')['revision']
        host.call('/api/v2/workspaces', dict(id='demo', packs=[], revision=revision), 'manage')
        base = '/api/v2/workspaces/demo/blueprints'
        initial = host.call(base, token='manage')
        uid = host.call('/api/v2/me', token='session')['principal']
        with database() as manager:
            lock = install(manager)
            assert registry('demo').release('demo/village@1.0.0').id == 'village'
            plan = inspect_profile(manager, 'bundle', lock, revision)
            assert len(plan['releases']) == 5 and all(r['trust'] == 'trusted' for r in plan['releases'])
            stage_profile(manager, host.app.state.jobs, uid, 'bundle', lock, revision, plan['confirmation'])
        assert host.call(base, token='manage') == initial
        village = next(r for r in plan['releases'] if r['id'] == 'village')
        draft = dict(branch='main', expected_rev=initial['revision'], request_id=str(uuid4()),
                     source_lock_id=initial['lock_id'], changes=[dict(op='add', id='village', version=1,
                                                                     candidate_digest=village['document_digest'])])
        choice = host.call(base + '/resolve', dict(draft=draft), 'manage')
        review = dict(draft=draft, selection=choice['selection'])
        report = host.call(base + '/preview', review, 'author')
        assert len(report['packages']['added']) == 5
        host.call(base + '/apply', dict(**review, approval=report['approval'], confirm=True), 'author')
        result = host.call('/api/v2/workspaces/demo/query', dict(query='village.Read', params={'n': {'t': 'int', 'v': 41}}))
        assert result['complete'] and result['data']['v'][0]['v']['answer']['v'] == 42
        print(f'5 个蓝图包和 1 个整合包已发布并验证。资源站 {url}，工作区服务 {host.url}', flush=True)
        if keep:
            Event().wait()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--serve', action='store_true')
    args = parser.parse_args()
    with TemporaryDirectory() as tmp:
        env = {k: v for k, v in os.environ.items() if not k.startswith(('STORY_', 'REGISTRY_'))}
        env.update(STORY_WORKSHOP_HOME=str(Path(tmp) / 'workshop'), REGISTRY_REQUIRE_REVIEW='0',
                   REGISTRY_DATABASE_URL='sqlite:///' + str(Path(tmp) / 'registry.sqlite'),
                   REGISTRY_ADMIN_TOKEN=secrets.token_urlsafe(40))
        sys.exit(subprocess.call([sys.executable, '-c', 'from tools.workshop_smoke import smoke; '
                                  'import sys; smoke("--serve" in sys.argv)', *sys.argv[1:]], env=env))
