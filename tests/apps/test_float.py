"""Finite binary64 across the SDK, HTTP API, native binding and Studio."""
from math import copysign, inf, nan
from sys import float_info

from pydantic import TypeAdapter, ValidationError
import pytest

from meanwhile.apps.core import MeanwhileError
from meanwhile.apps.core.studio_validation import validate_override
from meanwhile.contracts import CompiledSummary, Value
from meanwhile.contracts.blueprints import BlueprintInstallation
from meanwhile.contracts.studio import StudioConfig
from meanwhile.sdk import Blueprint, field, statement
from meanwhile.server.routers.execution import Apply, Resume
from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.test_blueprint_host import LIB, ROOT, W, _edit


def test_float_http_and_msgpack_roundtrip(tmp_path):
    params = {key: dict(t='float', v=x) for key, x in dict(
        whole=1, zero=-0.0, fraction=1.2500000000000002, tiny=5e-324, large=float_info.max).items()}
    params['exact'] = dict(t='int', v=2**63 - 1)
    signature = {key: arg['t'] for key, arg in params.items()}
    pack = Blueprint('demo').component('Rate', target='node', fields={'x': field('float', default=1.25)})
    pack.view('Read', params=signature, body=[statement('project', fields={key: key for key in params})])
    assert pack.compile().views['demo.Read'] == signature
    with ephemeral_server(store_backend='sqlite') as server:
        server.app.state.deployment.packs = tmp_path
        _edit(server, pack.document())
        server.call(ROOT, dict(id='world', packs=['demo']), 'manage')
        studio = server.call(W + '/studio', token='manage')
        spec = studio['schemas']['demo.Rate']['schema']['fields']['x']
        assert spec['type'] == 'float' and spec['default'] == 1.25
        path = W + '/query'
        result = server.call(path, dict(query='demo.Read', params=params))
        assert result['data'] == dict(t='list', v=[dict(t='map', v=params)])
        actual = result['data']['v'][0]['v']
        assert type(actual['whole']['v']) is float and copysign(1, actual['zero']['v']) == 1
        for v in (True, '1.25', None, nan, inf, -inf, 10**400):
            bad = dict(params, fraction=dict(t='float', v=v))
            error = server.call(path, dict(query='demo.Read', params=bad), expected=422)
            assert error['error']['code'] == 'SCHEMA_INVALID'
        doc = pack.document()
        doc['components']['Rate']['fields']['x']['default'] = nan
        body = dict(document=doc, expected_revision=server.call(LIB, token='manage')['revision'])
        server.call(LIB + '/demo', body, 'manage', expected=422, method='PUT')


def test_float_strict_nested_values_and_blueprint_parameters():
    values = dict(t='list', v=[dict(t='float', v=1.25), dict(t='float', v=-0.0)])
    batch = dict(request_id='test', commands=[dict(action='Scale', scope='s', args=dict(x=values))])
    args = Apply(expected_rev=0, batch=batch).batch.commands[0].args
    resume = Resume(continuation='id', payload=dict(kind='barrier_replies', replies=dict(x=values)))
    assert args == resume.payload.replies
    assert copysign(1, args['x'].v[1].v) == 1
    for bad in [dict(t='float'), dict(t='float', v='1'), dict(t='int', v=1.0)]:
        with pytest.raises(ValidationError):
            Value(t='map', v={'x': bad})

    params = dict(x=1.25, zero=-0.0, exact=2**63 - 1, flag=True)
    actual = BlueprintInstallation(id='demo', mode='matching', params=params).params
    assert actual == params and copysign(1, actual['zero']) == 1
    for v in (nan, inf, 2**63):
        with pytest.raises(ValidationError):
            BlueprintInstallation(id='demo', mode='matching', params={'x': v})


def test_float_field_defaults_and_studio_bindings():
    spec = field('list(optional(float))', default=[None, -0.0])
    assert copysign(1, spec['default'][1]) == 1
    with pytest.raises(ValueError):
        field('float', default=inf)

    schema = CompiledSummary(pack_digest=[0] * 32, schemas={}, ops=dict(queries={}, actions={}),
                             views={'Scale': dict(factor='float', samples='list(optional(float))')})
    adapter = TypeAdapter(StudioConfig)
    params = dict(factor='$x', samples=[1.25, '-.5e2', None, dict(t='float', v=1e100)])
    module = dict(kind='query', title='Scale', viz=dict(type='raw'), source=dict(op='Scale', params=params))
    source = dict(format='meanwhile.studio/1', id='demo', workspace=dict(pages={}, default_tabs=[]),
                  variables=dict(x=dict(label='Rate', type='float', default=1e100)), modules=dict(m=module))
    validate_override(adapter.validate_python(source), schema)
    for value in (True, '1.25', nan, inf):
        with pytest.raises(ValidationError):
            adapter.validate_python(dict(source, variables=dict(x=dict(label='x', type='float', default=value))))
    for value in (True, '1e999', '0x10', '', dict(t='int', v=1), dict(t='float', v='1.25')):
        params['factor'] = value
        with pytest.raises(MeanwhileError):
            validate_override(adapter.validate_python(source), schema)
