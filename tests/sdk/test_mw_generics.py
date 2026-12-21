"""Native generics must survive ordinary SDK export, compilation and a real memory store."""
from pathlib import Path

import meanwhile_v2
import msgpack

from meanwhile.apps.core import WorkspaceService
from meanwhile.apps.core.native import NativeEngine, unpack_value
from meanwhile.contracts import ApplyRequest, AuthorityToken, QueryRequest, ScopeGrant, StoreOptions
from meanwhile.sdk.mw import compile_mw, read_documents

ROOT = Path(__file__).resolve().parents[2]


def test_generic_checks_are_type_specific_and_survive_export():
    example = ROOT / 'docs/v2/examples/generics.mw'
    checks, demo = read_documents([ROOT / 'packs/std/checks/blueprint.mw', example])
    compile_mw(example.read_text(encoding='utf8'), dependencies=[checks])
    engine = NativeEngine(meanwhile_v2, msgpack)
    engine.open('test', 'memory:', StoreOptions(docs=[checks, demo]))
    service = WorkspaceService(engine)

    def token(purpose):
        return AuthorityToken(principal='tester', purpose=purpose, auth_epoch=1,
                              scope_grants={'s': ScopeGrant(perms=['read', 'write'])})

    init = ApplyRequest(expected_rev=0, token=token('user_write'), batch={
        'request_id': 'init', 'commands': [dict(scope='s', action='demo.generics.Initialize', args={})]})
    assert service.apply('test', init)['revision'] == 1
    item = dict(t='ref', v=dict(origin='persistent', scope='s', id=dict(kind='node', id='window')))
    for days, cents, allowed in [(1, 1, True), (7300, 999, True), (7301, 1000, False)]:
        # Decimal40 的 scale 是十进制指数；分转元为 cents × 10⁻²。
        params = dict(item=item, days=dict(t='int', v=days),
                      price=dict(t='decimal', v=dict(coeff=[1, [cents]], scale=-2)))
        reply = service.query('test', QueryRequest(token=token('user_query'), query='demo.generics.Allowed', params=params))
        assert reply['complete'] and reply['revision'] == 1
        assert unpack_value(reply['data']) == [dict(validDays=allowed, validPrice=allowed, exact=True, wrongType=False)]
