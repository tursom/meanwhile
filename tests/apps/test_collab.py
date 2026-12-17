import meanwhile_v2
import msgpack
import pytest

from meanwhile.apps.collab import ChangeService, ImpactQueryService, ReviewService
from meanwhile.apps.core import MeanwhileError, WorkspaceService
from meanwhile.apps.core.native import NativeEngine
from meanwhile.contracts import (
    ApplyRequest, AuthorityToken, CommandBatch, CommandCall, ErrorCode, QueryRequest,
    ResumeRequest, ScopeGrant, StoreOptions, Value,
)
from meanwhile.sdk import Blueprint, field, statement


class Engine:
    def __init__(self, *results):
        self.results = iter(results)
        self.replies = []

    def apply(self, workspace_id, req):
        self.write = workspace_id, req
        return next(self.results)

    def query(self, workspace_id, req):
        self.read = workspace_id, req
        return next(self.results)

    def resume(self, workspace_id, req):
        self.replies.append((workspace_id, ResumeRequest.model_validate(req)))
        return next(self.results)


class Adapter:
    def __init__(self, *chunks):
        self.chunks = iter(chunks)
        self.calls = []

    def search(self, *, principal, req):
        self.calls.append((principal, req))
        chunk = next(self.chunks)
        if isinstance(chunk, Exception):
            raise chunk
        return chunk

    fetch_overlay = search


@pytest.fixture
def query():
    token = AuthorityToken(principal='alice', purpose='user_query', auth_epoch=5, scope_grants={
        'team': ScopeGrant(perms=['read']), 'other': ScopeGrant(perms=['read']),
        'denied': ScopeGrant(perms=['write']),
    })
    return QueryRequest(token=token, branch='release', at=9, query='km.api.Grounded')


def search_wave(**fields):
    request = dict(search_index='km.api.notes', authorized_scopes=['team'],
                   snapshot_rev=9, limit=2, query_text='退款')
    return dict(status='needs_search', continuation='c1', requests=[{**request, **fields}])


def overlay_wave(scope='team'):
    return dict(status='needs_overlay', continuation='c2', requests=[
        dict(evidence_ref='trace:7', required_comps=['km.api.Invocation'], authority_scope=scope),
    ])


def done(complete=True):
    return dict(status='done', revision=9, view_version=[1] * 32, data={'t': 'list', 'v': []},
                complete=complete, degraded=None if complete else 'semantic_index_lag')


def hits(scope='team', rev=9):
    ref = dict(origin='persistent', scope=scope, id={'kind': 'node', 'id': 'n'})
    return dict(kind='loaded', search_index='km.api.notes', indexed_rev=rev,
                hits=[dict(entity=ref, score_micros=407)])


def overlay(scope='team'):
    return dict(kind='loaded', evidence_ref='trace:7', batch=dict(overlay_id=2, authority_scope=scope,
                nodes=[dict(id='n', generation=1, components={7: {'t': 'map', 'v': {}}})]))


@pytest.mark.parametrize('service,action', [(ChangeService, 'km.api.Publish'),
                                            (ReviewService, 'km.collab.Review')])
def test_submit_forwards_the_exact_batch_and_preserves_barriers(query, service, action):
    pending = dict(status='suspended', continuation='pause', barriers=[dict(
        task_id='t', target_scope='team', reason='conflict', input_slice={'t': 'null'})],
        search_requests=[], overlay_requests=[])
    engine = Engine(pending)
    query.token.purpose = 'user_write'
    query.token.scope_grants['team'].perms.append('write')
    req = ApplyRequest(token=query.token, branch=query.branch, expected_rev=9,
                       batch=CommandBatch(request_id='r', commands=[CommandCall(action=action, scope='team')]))
    assert service(WorkspaceService(engine)).submit('w', req) == pending
    assert engine.write == ('w', req.model_dump())
    assert not engine.replies
    req.token.scope_grants['team'].perms.append('author')
    with pytest.raises(MeanwhileError) as bypass:
        service(WorkspaceService(engine)).submit('w', req)
    assert bypass.value.code == ErrorCode.UNAUTHORIZED


def test_search_then_overlay_preserves_principal_prefilter_and_continuations(query):
    search, evidence = search_wave(), overlay_wave()
    engine = Engine(search, evidence, done(False))
    adapter = Adapter(hits(rev=8), overlay())
    result = ImpactQueryService(WorkspaceService(engine), adapter, adapter).execute('w', query)
    assert result == done(False)
    assert engine.read == ('w', query.model_dump())
    assert adapter.calls == [('alice', search['requests'][0]), ('alice', evidence['requests'][0])]
    assert [(key, r.token, r.continuation) for key, r in engine.replies] == [
        ('w', query.token, 'c1'), ('w', query.token, 'c2')]
    first, second = [r.payload for _, r in engine.replies]
    assert first.kind == 'search' and first.chunks[0].indexed_rev == 8
    assert first.chunks[0].hits[0].score_micros == 407
    assert second.kind == 'overlays' and second.chunks[0].batch.nodes[0].components[7].t == 'map'


@pytest.mark.parametrize('offline', [True, False])
def test_missing_or_offline_adapters_resume_with_unavailable_chunks(query, offline):
    evidence = overlay_wave()
    evidence['requests'] += overlay_wave('other')['requests']
    engine = Engine(search_wave(), evidence, done(False))
    adapter = Adapter(TimeoutError(), PermissionError(), ConnectionError()) if offline else None
    assert ImpactQueryService(WorkspaceService(engine), adapter, adapter).execute('w', query) == done(False)
    first, second = [r.payload for _, r in engine.replies]
    assert first.chunks[0].kind == 'unavailable' and first.chunks[0].search_index == 'km.api.notes'
    assert [(chunk.kind, chunk.evidence_ref) for chunk in second.chunks] == [('unavailable', 'trace:7')] * 2


@pytest.mark.parametrize('wave', [search_wave(authorized_scopes=['team', 'denied']),
                                  search_wave(authorized_scopes=[]), overlay_wave('unknown')])
def test_no_external_disclosure_for_unreadable_scopes(query, wave):
    engine, adapter = Engine(wave), Adapter()
    with pytest.raises(MeanwhileError) as denied:
        ImpactQueryService(WorkspaceService(engine), adapter, adapter).execute('w', query)
    assert denied.value.code == ErrorCode.UNAUTHORIZED
    assert not adapter.calls and not engine.replies


def test_no_external_dispatch_with_missing_identity_wrong_snapshot_or_excessive_fanout(query):
    oversized = overlay_wave()
    oversized['requests'] *= 129
    engine = Engine(search_wave(snapshot_rev=10), oversized)
    adapter = Adapter()
    service = ImpactQueryService(WorkspaceService(engine), adapter, adapter)
    for code in (ErrorCode.INVALID_CONTINUATION, ErrorCode.BUDGET_EXCEEDED):
        with pytest.raises(MeanwhileError) as error:
            service.execute('w', query)
        assert error.value.code == code
    query.token.principal = ''
    with pytest.raises(MeanwhileError) as denied:
        service.execute('w', query)
    assert denied.value.code == ErrorCode.UNAUTHORIZED
    assert not adapter.calls and not engine.replies


@pytest.mark.parametrize('wave,chunk,code', [
    (search_wave(), hits('other'), ErrorCode.UNAUTHORIZED),
    (search_wave(), hits(rev=10), ErrorCode.INVALID_CONTINUATION),
    (search_wave(limit=0), hits(), ErrorCode.INVALID_CONTINUATION),
    (search_wave(), dict(hits(), search_index='other'), ErrorCode.INVALID_CONTINUATION),
    (overlay_wave(), overlay('other'), ErrorCode.UNAUTHORIZED),
    (overlay_wave(), dict(overlay(), evidence_ref='other'), ErrorCode.INVALID_CONTINUATION),
    (overlay_wave(), {'kind': 'loaded'}, ErrorCode.SCHEMA_INVALID),
])
def test_mismatched_or_invalid_chunks_never_reach_resume(query, wave, chunk, code):
    engine, adapter = Engine(wave), Adapter(chunk)
    with pytest.raises(MeanwhileError) as denied:
        ImpactQueryService(WorkspaceService(engine), adapter, adapter).execute('w', query)
    assert denied.value.code == code
    assert not engine.replies


def test_repeated_continuation_and_unbounded_waves_are_rejected(query):
    engine = Engine(search_wave(), search_wave())
    with pytest.raises(MeanwhileError) as repeated:
        ImpactQueryService(WorkspaceService(engine)).execute('w', query)
    assert repeated.value.code == ErrorCode.INVALID_CONTINUATION
    assert len(engine.replies) == 1
    engine = Engine(*(dict(search_wave(), continuation=str(i)) for i in range(100)))
    with pytest.raises(MeanwhileError) as exhausted:
        ImpactQueryService(WorkspaceService(engine)).execute('w', query)
    assert exhausted.value.code == ErrorCode.BUDGET_EXCEEDED
    assert 0 < len(engine.replies) < 100


def test_native_offline_search_and_evidence_downgrade(query):
    doc = Blueprint('demo').component('Text', target='node', fields={'body': field('str')})
    doc.search_index('notes', target='Text', fields=['body'], analyzers=['token_bm25'])
    doc.query('Lookup', params={'term': 'str'}, body=[
        statement('semantic_search', index='notes', query='term', limit=3)])
    doc.query('Trace', params={'term': 'str'}, body=[statement('expand_overlay', evidence_ref='term')])
    engine = NativeEngine(meanwhile_v2, msgpack)
    engine.open('w', 'memory:', StoreOptions(docs=[doc.document()]))
    service = ImpactQueryService(WorkspaceService(engine))
    # The literal locator has no entity from which to infer its scope.
    query.token.scope_grants = {'team': query.token.scope_grants['team']}
    for operation in ('demo.Lookup', 'demo.Trace'):
        req = QueryRequest(token=query.token, query=operation, params={'term': Value(t='str', v='fact')})
        result = service.execute('w', req)
        assert result['status'] == 'done' and not result['complete']
        if operation == 'demo.Lookup':
            assert result['degraded'] == 'semantic_index_lag'
