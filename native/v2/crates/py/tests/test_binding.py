"""Exercise real ABI bytes and the same authored pack on every storage engine."""
import inspect
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import msgpack
import pytest
from pydantic import TypeAdapter, ValidationError

import meanwhile_v2 as native
from meanwhile.contracts import (
    ApplyOutcome, ApplyRequest, AuthorityToken, CommandBatch, CommandCall, ErrorCode,
    ErrorEnvelope, ManageCommand, QueryOutcome, QueryRequest, ResumeRequest,
    ScopeGrant, StoreOptions, Value,
)
from meanwhile.sdk import Blueprint, compile_blueprint, field, statement as op


def stepped():
    doc = Blueprint('std.time_stepped')
    doc.component('SteppedClock', target='node', fields={
        'now': field('int', min=0, default=0), 'unit': field('str', default='minute'),
    })
    doc.component('DueAt', target='node', fields={
        'clock': field('ref(node)'), 'at': field('int'), 'active': field('bool'),
    })
    doc.capability('AdvancableClock', 'has(self, SteppedClock)')
    doc.index('stepped_due', target='DueAt', where='active == true',
              order_by=['clock', 'at', 'entity_id'])
    doc.extension_point('BreakpointSource', params={'clock': 'ref(node)', 'now': 'int',
                        'target': 'int'}, returns='optional(int)', reducer='min_non_null')
    doc.occurrence('IntervalElapsed', {'clock': 'ref(node)', 'start': 'int',
                                       'end': 'int', 'checkpoint': 'bool'})
    doc.action('Schedule', required_perm='write',
               params={'item': 'ref(node)', 'clock': 'ref(node)', 'at': 'int'},
               body=[op('patch', target='item', component='DueAt',
                        fields={'clock': 'clock', 'at': 'at', 'active': 'true'})])
    doc.action('Advance', required_perm='write', guards=['delta > 0'],
               params={'clock': 'ref(node)', 'delta': 'int'}, body=[
                   op('step_loop', clock='clock', component='SteppedClock', field='now',
                      target='get(clock, SteppedClock.now) + delta', index='stepped_due',
                      hook='BreakpointSource', max_steps=256, body=[
                          op('emit', occurrence='IntervalElapsed', fields={
                              'clock': 'clock', 'start': 'start', 'end': 'end',
                              'checkpoint': 'checkpoint'}), op('yield_boundary')])])
    doc.reaction('IntervalElapsed', where='event.checkpoint', body=[
        op('barrier', kind='must_complete', reason='checkpoint', fields={'at': 'event.end'})])
    doc.view('Clock', params={'clock': 'ref(node)'}, body=[
        op('project', fields={'now': 'get(clock, SteppedClock.now)'})])
    return doc


def wire(obj):
    return msgpack.packb(obj.model_dump(by_alias=True), use_bin_type=True)


def result(raw, schema):
    assert type(raw) is bytes
    return TypeAdapter(schema).validate_python(msgpack.unpackb(raw, strict_map_key=False))


def node(name):
    return Value(t='ref', v={'origin': 'persistent', 'scope': 's', 'id': {'kind': 'node', 'id': name}})


def token(epoch=1):
    return AuthorityToken(principal='tester', purpose='user_write', auth_epoch=epoch,
                          scope_grants={'s': ScopeGrant(perms=['read', 'write'])})


def command(action, **args):
    return CommandCall(action='std.time_stepped.' + action, scope='s', args=args)


def request(revision, key, *commands, preview=False):
    return wire(ApplyRequest(expected_rev=revision, token=token(), batch=CommandBatch(
        request_id=key, commands=list(commands), preview=preview)))


def test_sdk_compiles_exact_fixture_and_surface():
    exported = {name for name in native.__all__ if inspect.isbuiltin(getattr(native, name))}
    assert exported == {'compile_blueprint', 'open_store', 'apply', 'query', 'resume', 'manage'}
    assert set(native.__all__) == exported | {'MeanwhileNativeError', 'StoreHandle'}
    source = (Path(__file__).parents[1] / 'src' / 'lib.rs').read_text()
    assert source.count('#[' + 'pyfunction]') == 6
    assert 'py.' + 'import' not in source and 'py.detach(' in source
    doc = stepped()
    summary = doc.compile()
    assert summary.enums == {} and 'enums' not in summary.model_dump()
    assert bytes(summary.pack_digest).hex() == 'ec65860db31ab084db16d225d7067083399136e457a0a383fb3941280e8e8c91'
    assert 'std.time_stepped.Advance' in summary.ops.actions
    assert 'std.time_stepped.Clock' in summary.views
    assert summary.schemas['std.time_stepped.DueAt'].id == 128
    assert summary.schemas['std.time_stepped.SteppedClock'].id == 129
    snapshot = doc.document()
    snapshot['actions'].clear()
    assert doc.compile() == summary
    assert field('optional(str)', default=None) != field('optional(str)')


def test_float_payload_is_numeric_finite_and_normalizes_zero():
    doc = Blueprint('measure').view('Echo', params={'x': 'float'}, body=[
        op('project', fields={'x': 'x'})])
    store = native.open_store('memory:', wire(StoreOptions(docs=[doc.document()])))
    req = QueryRequest(token=token(), query='measure.Echo', params={'x': Value(t='float', v=1.25)})
    raw = req.model_dump(by_alias=True)

    def echo(n):
        raw['params']['x']['v'] = n
        reply = native.query(store, msgpack.packb(raw, use_bin_type=True))
        return msgpack.unpackb(reply)['data']['v'][0]['v']['x']

    assert echo(1.25) == {'t': 'float', 'v': 1.25}
    assert msgpack.packb(echo(-0.0)['v']) == msgpack.packb(0.0)
    for invalid in ['1.25', float('nan'), float('inf'), -float('inf')]:
        with pytest.raises(native.MeanwhileNativeError):
            echo(invalid)


def test_nonfinite_blueprint_default_cannot_turn_into_optional_null():
    doc = Blueprint('measure').component('Data', target='node', fields={
        'reading': field('optional(float)', default=None)}).document()
    opts = StoreOptions(docs=[doc], roots=['measure'])
    store = native.open_store('memory:', wire(opts))

    def manage(cmd, **kwargs):
        return msgpack.unpackb(native.manage(store, msgpack.packb(dict(cmd=cmd, branch='main', **kwargs))))

    state = manage('blueprint_state')
    args = dict(docs=[doc], roots=opts.roots, expected_rev=state['revision'], source_lock_id=state['lock_id'])
    assert manage('blueprint_resolve', **args)['target_lock_id']
    doc['components']['Data']['fields']['reading']['default'] = float('nan')
    with pytest.raises(native.MeanwhileNativeError):
        native.compile_blueprint(msgpack.packb([doc]))
    with pytest.raises(native.MeanwhileNativeError):
        manage('blueprint_resolve', **args)


def test_enum_declarations():
    values = ['pending', 'done']
    doc = Blueprint('tasks').enum('Status', values)
    values.clear()
    assert doc.document()['enums'] == {'Status': {'open': False, 'values': ['pending', 'done']}}
    with pytest.raises(ValueError, match='duplicate declaration'):
        doc.enum('Status', ['other'])
    with pytest.raises(TypeError):
        doc.extend_enum('base.Status', 'more')


def test_compiled_enums_include_extensions_and_qualified_types():
    base = Blueprint('a.b').enum('Status', ['pending', 'done'], open=True)
    base.component('Task', target='node', fields={'state': field('Status')})
    base.view('States', params={'states': 'list(optional(Status))'}, body=[
        op('project', fields={'states': 'states'})])
    addon = Blueprint('addon').require('a.b').extend_enum('a.b.Status', ['more'])
    summary = addon.compile(base)
    assert summary.enums['a.b.Status'].model_dump() == {'open': True, 'values': ['done', 'more', 'pending']}
    assert summary.schemas['a.b.Task'].definition['fields']['state']['type'] == 'a.b.Status'
    assert summary.views['a.b.States'] == {'states': 'list(optional(a.b.Status))'}


@pytest.mark.parametrize('scheme', ['memory', 'sqlite', 'blobdb'])
def test_stepped_end_to_end(scheme, tmp_path):
    doc = stepped().action('Init', required_perm='write', params={'clock': 'ref(node)'},
                           body=[op('patch', target='clock', component='SteppedClock', fields={'now': '0'})])
    doc.compile()
    uri = 'memory:' if scheme == 'memory' else f'{scheme}:{tmp_path / "db"}'
    options = StoreOptions(docs=[doc.document()], initial_nodes={'s': ['clock', 'task']})
    store = native.open_store(uri, wire(options))
    clock = node('clock')
    setup = request(1, 'init', command('Init', clock=clock),
                    command('Schedule', item=node('task'), clock=clock, at=Value(t='int', v=3)))
    assert result(native.apply(store, setup), ApplyOutcome).revision == 2
    query = wire(QueryRequest(token=token(), query='std.time_stepped.Clock', params={'clock': clock}))
    before = result(native.query(store, query), QueryOutcome)
    assert before.complete and before.revision == 2
    advance = request(2, 'advance', command('Advance', clock=clock, delta=Value(t='int', v=10)))
    suspended = result(native.apply(store, advance), ApplyOutcome)
    assert suspended.status == 'suspended'
    barrier, = suspended.barriers
    assert barrier.input_slice.v['at'].v == 3
    assert result(native.query(store, query), QueryOutcome) == before
    reply = wire(ResumeRequest(token=token(), continuation=suspended.continuation,
                payload={'kind': 'barrier_replies', 'replies': {barrier.task_id: {'t': 'bool', 'v': True}}}))
    assert result(native.resume(store, reply), ApplyOutcome).revision == 3
    with pytest.raises(native.MeanwhileNativeError) as expired:
        native.resume(store, reply)
    assert expired.value.code == 'INVALID_CONTINUATION'
    if scheme != 'memory':
        del store
        store = native.open_store(uri, wire(StoreOptions(docs=options.docs)))
    assert result(native.apply(store, advance), ApplyOutcome).replayed
    after = result(native.query(store, query), QueryOutcome)
    assert after.revision == 3 and after.view_version != before.view_version
    assert after.data.v[0].v['now'].v == 10
    cmd = TypeAdapter(ManageCommand).validate_python({'cmd': 'create_branch', 'name': 'fork',
                                                     'from_branch': 'main', 'at': 2})
    assert result(native.manage(store, wire(cmd)), Value).v['revision'].v == 4
    with ThreadPoolExecutor(max_workers=4) as pool:
        reads = pool.map(lambda _: result(native.query(store, query), QueryOutcome), range(16))
        assert all(item == after for item in reads)


@pytest.mark.parametrize('scheme', ['memory', 'sqlite', 'blobdb'])
def test_created_entities_survive_resume_and_ids_stay_retired(scheme, tmp_path):
    doc = stepped().component('Link', target='edge', fields={})
    doc.action('Build', required_perm='write', params={'clock': 'ref(node)'}, body=[
        op('create_node', id='"new"', bind='created', components={'SteppedClock': {'now': '3'}}),
        op('barrier', kind='must_complete', reason='checkpoint', fields={'item': 'created'}),
        op('create_edge', id='"link"', to='clock', components={'Link': {}}, **{'from': 'created'}),
        op('set_field', target='created', component='SteppedClock', field='now', value='4')])
    doc.action('Drop', required_perm='write', params={'item': 'ref(node)', 'link': 'ref(edge)'}, body=[
        op('delete_edge', target='link'), op('delete_node', target='item')])
    uri = 'memory:' if scheme == 'memory' else f'{scheme}:{tmp_path / "db"}'
    docs = [doc.document()]
    store = native.open_store(uri, wire(StoreOptions(docs=docs, initial_nodes={'s': ['root']})))
    build = command('Build', clock=node('root'))
    pending = result(native.apply(store, request(1, 'build', build)), ApplyOutcome)
    barrier, = pending.barriers
    assert barrier.input_slice.v['item'] == node('new')
    query = QueryRequest(token=token(), query='std.time_stepped.Clock', params={'clock': node('new')})
    with pytest.raises(native.MeanwhileNativeError) as before:
        native.query(store, wire(query))
    assert before.value.code == 'NOT_FOUND'
    reply = wire(ResumeRequest(token=token(), continuation=pending.continuation,
                payload={'kind': 'barrier_replies', 'replies': {barrier.task_id: {'t': 'bool', 'v': True}}}))
    assert result(native.resume(store, reply), ApplyOutcome).revision == 2
    assert result(native.query(store, wire(query)), QueryOutcome).data.v[0].v['now'].v == 4
    link = Value(t='ref', v={'origin': 'persistent', 'scope': 's', 'id': {'kind': 'edge', 'id': 'link'}})
    drop = request(2, 'drop', command('Drop', item=node('new'), link=link))
    assert result(native.apply(store, drop), ApplyOutcome).revision == 3
    if scheme != 'memory':
        del store
        store = native.open_store(uri, wire(StoreOptions(docs=docs)))
    assert result(native.apply(store, drop), ApplyOutcome).replayed
    with pytest.raises(native.MeanwhileNativeError) as removed:
        native.query(store, wire(query))
    assert removed.value.code == 'NOT_FOUND'
    query.at = 2
    assert result(native.query(store, wire(query)), QueryOutcome).data.v[0].v['now'].v == 4
    with pytest.raises(native.MeanwhileNativeError) as reused:
        native.apply(store, request(3, 'recreate', build))
    assert reused.value.code == 'GUARD_REJECTED'


def test_error_codes_spans_and_wire_validation():
    with pytest.raises(native.MeanwhileNativeError) as error:
        stepped().view('Bad', body=[op('project', fields={'bad': 'missing'})]).compile()
    exc = error.value
    envelope = ErrorEnvelope(error=vars(exc))
    assert envelope.error.code in (ErrorCode.COMPILE_ERROR, ErrorCode.SCHEMA_INVALID)
    assert envelope.error.span.pack_id == 'std.time_stepped' and exc.written is False
    with pytest.raises(native.MeanwhileNativeError) as invalid:
        compile_blueprint([{**stepped().document(), 'unknown': 1}])
    assert invalid.value.code == 'SCHEMA_INVALID'
    for bad in (b'', b'\x90\x90', b'\xc1'):
        with pytest.raises(native.MeanwhileNativeError) as caught:
            native.compile_blueprint(bad)
        assert caught.value.code == 'SCHEMA_INVALID' and caught.value.span is None
    with pytest.raises(native.MeanwhileNativeError):
        native.open_store('memory:', msgpack.packb({'unexpected': 1}))
    for value in (True, 1.5, 2**63, '1', None):
        with pytest.raises(ValidationError):
            Value(t='int', v=value)
    with pytest.raises(ValidationError):
        TypeAdapter(ManageCommand).validate_python({'cmd': 'list_branches', 'extra': 0})


@pytest.mark.parametrize('kind', ['overlays', 'search'])
def test_query_continuations_are_handle_and_epoch_bound(kind):
    doc = Blueprint('source').component('Text', target='node', fields={'body': field('str')})
    doc.search_index('notes', target='Text', fields=['body'], analyzers=['token_bm25'])
    if kind == 'overlays':
        stmt = op('expand_overlay', evidence_ref='locator')
        chunk = {'kind': 'unavailable', 'evidence_ref': 'id', 'reason': 'offline'}
    else:
        stmt = op('semantic_search', index='notes', query='locator', limit=3)
        chunk = {'kind': 'unavailable', 'search_index': 'source.notes', 'reason': 'offline'}
    doc.query('Read', params={'locator': 'str'}, body=[stmt])
    opts = wire(StoreOptions(docs=[doc.document()]))
    db, other = (native.open_store('memory:', opts) for _ in range(2))
    req = wire(QueryRequest(query='source.Read', token=token(), params={'locator': Value(t='str', v='id')}))
    payload = {'kind': kind, 'chunks': [chunk]}
    pending = result(native.query(db, req), QueryOutcome)
    assert pending.status == ('needs_search' if kind == 'search' else 'needs_overlay')
    reply = wire(ResumeRequest(token=token(), continuation=pending.continuation, payload=payload))
    with pytest.raises(native.MeanwhileNativeError) as mismatch:
        native.resume(other, reply)
    assert mismatch.value.code == 'INVALID_CONTINUATION'
    done = result(native.resume(db, reply), QueryOutcome)
    assert done.status == 'done' and not done.complete
    pending = result(native.query(db, req), QueryOutcome)
    revoked = wire(ResumeRequest(token=token(2), continuation=pending.continuation, payload=payload))
    with pytest.raises(native.MeanwhileNativeError) as expired:
        native.resume(db, revoked)
    assert expired.value.code == 'AUTH_EPOCH_EXPIRED'


def test_disk_pack_lock_rejects_changes_and_double_initialization(tmp_path):
    uri = f'sqlite:{tmp_path / "world"}'
    opts = wire(StoreOptions(docs=[stepped().document()], initial_nodes={'s': ['clock']}))
    native.open_store(uri, opts)
    for conflict in (opts, wire(StoreOptions())):
        with pytest.raises(native.MeanwhileNativeError) as err:
            native.open_store(uri, conflict)
        assert err.value.code == 'VERSION_CONFLICT'
    db = native.open_store(uri, wire(StoreOptions(docs=[stepped().document()])))
    response = result(native.manage(db, msgpack.packb({'cmd': 'list_branches'})), Value)
    assert response.v['branches'].v['main'].v == 1
