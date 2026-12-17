"""Synthetic v2 workload shared by storage benchmarks and transfer checks."""
from contextlib import contextmanager

import meanwhile_v2
import msgpack

from meanwhile.apps.core.native import NativeEngine, unpack_value
from meanwhile.contracts import ApplyRequest, QueryRequest, StoreOptions
from meanwhile.sdk import Blueprint, field, statement


# A bare identity costs one bootstrap revision. Empty timeline fixtures instead
# start at revision zero and commit Tick without any bootstrap or graph writes.
DOC = (Blueprint('bench')
       .component('Page', target='node', fields={'body': field('str'), 'pose': field('str')})
       .action('Write', required_perm='write', params={'page': 'ref(node)', 'body': 'str', 'pose': 'str'},
               body=[statement('patch', target='page', component='Page', fields={'body': 'body', 'pose': 'pose'})])
       .action('Tell', required_perm='write', params={'text': 'str'},
               body=[statement('deliver', channel='story', fields={'text': 'text'})])
       .action('Tick', required_perm='write', body=[])
       .view('Read', params={'page': 'ref(node)'}, body=[statement('project', fields={
           'body': 'get(page, Page.body)', 'pose': 'get(page, Page.pose)'})]).document())
OPTIONS = StoreOptions(docs=[DOC])
TOKEN = dict(principal='bench', purpose='user_write', auth_epoch=1, scope_grants={'s': {'perms': ['read', 'write']}})


@contextmanager
def opened(path, backend, *, create=False, nodes=('page',)):
    if create and path.exists():
        raise FileExistsError(path)
    if not create and not path.exists():
        raise FileNotFoundError(path)
    engine = NativeEngine(meanwhile_v2, msgpack)
    options = StoreOptions(docs=[DOC], initial_nodes={'s': list(nodes)}) if create and nodes else OPTIONS
    engine.open('bench', f'{backend}:{path.absolute()}', options)
    try:
        yield engine
    finally:
        engine.close('bench')


def page_ref(slot):
    return dict(t='ref', v=dict(origin='persistent', scope='s', id=dict(kind='node', id=slot)))


def write_page(slot, body, pose):
    return dict(action='bench.Write', scope='s', args=dict(
        page=page_ref(slot), body=dict(t='str', v=body), pose=dict(t='str', v=pose)))


def batch(rev, key, commands, branch='main'):
    return ApplyRequest(branch=branch, expected_rev=rev, token=TOKEN,
                        batch=dict(request_id=key, commands=commands)).model_dump()


def request(rev, key, body=None, pose='', *, slot='page', branch='main', echo=True):
    if body is None:
        return batch(rev, key, [dict(action='bench.Tick', scope='s')], branch)
    commands = [write_page(slot, body, pose)]
    if echo:
        # Exercise inbox, outbox, provenance and receipt storage as well as the component.
        commands.append(dict(action='bench.Tell', scope='s', args={'text': dict(t='str', v=body)}))
    return batch(rev, key, commands, branch)


def check_commit(result, revision, *, replayed=False):
    if (result['status'] != 'committed' or result['revision'] != revision
            or result['replayed'] is not replayed):
        raise RuntimeError(f'unexpected commit at revision {revision}: {result}')


def query(rev, slot='page', branch='main'):
    return QueryRequest(branch=branch, at=rev, token={**TOKEN, 'purpose': 'user_query'},
                        query='bench.Read', params={'page': page_ref(slot)}).model_dump()


def check_page(result, rev, body, pose):
    if (result['status'] != 'done' or not result['complete'] or result['revision'] != rev
            or unpack_value(result['data']) != [dict(body=body, pose=pose)]):
        raise RuntimeError(f'page mismatch at revision {rev}')
