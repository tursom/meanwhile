"""Run .mw examples through the native compiler and memory store."""
import json
import re
from pathlib import Path

import meanwhile_v2
import msgpack
import pytest

from meanwhile.apps.core import MeanwhileError, WorkspaceService
from meanwhile.apps.core.local import read_packs
from meanwhile.apps.core.native import NativeEngine, unpack_value
from meanwhile.contracts import (ApplyRequest, AuthorityToken, ErrorCode, QueryRequest,
                                 ResumeRequest, ScopeGrant, StoreOptions)
from meanwhile.sdk import compile_blueprint
from meanwhile.sdk.mw import compile_mw, parse_mw


ROOT = Path(__file__).resolve().parents[2]
CLOCK = 'std.time_stepped.'
BATTLE = 'demo.battle.'


def load_mw(path, source):
    doc = parse_mw(source, filename=str(path))
    summary = compile_mw(source, filename=str(path))
    assert summary == compile_blueprint([doc])
    return doc, summary


def workspace(doc, **initial):
    engine = NativeEngine(meanwhile_v2, msgpack)
    engine.open('test', 'memory:', StoreOptions(docs=[doc], **initial))
    return WorkspaceService(engine)


def node(name):
    return dict(t='ref', v=dict(origin='persistent', scope='s', id=dict(kind='node', id=name)))


def number(n):
    return dict(t='int', v=n)


def token(purpose, *perms):
    return AuthorityToken(principal='tester', purpose=purpose, auth_epoch=1,
                          scope_grants={'s': ScopeGrant(perms=['read', *perms])})


def apply(service, rev, action, *, auth=None, **args):
    req = ApplyRequest(expected_rev=rev, token=auth or token('user_write', 'write'), batch={
        'request_id': f'{rev}-{action}', 'commands': [dict(scope='s', action=action, args=args)]})
    return service.apply('test', req)


def commit(service, rev, action, **args):
    result = apply(service, rev, action, **args)
    assert result['status'] == 'committed' and result['revision'] == rev + 1


def query(service, rev, name, **params):
    result = service.query('test', QueryRequest(token=token('user_query'), query=name, params=params))
    assert result['status'] == 'done' and result['complete'] and result['revision'] == rev
    return unpack_value(result['data'])


def run_clock(doc):
    link = dict(src='clock', dst='alarm', components={CLOCK + 'Wakes': {}})
    service = workspace(doc, initial_nodes={'s': ['clock', 'cancelled', 'task', 'alarm']},
                        initial_edges={'s': {'link': link}})
    clock = node('clock')

    def next_due(rev, through):
        return query(service, rev, CLOCK + 'NextDue', clock=clock, through=number(through))

    commit(service, 1, CLOCK + 'Initialize', auth=token('user_write', 'write', 'author'),
           clock=clock, now=number(10), unit=dict(t='str', v='minute'))
    commit(service, 2, CLOCK + 'Schedule', clock=clock, item=node('cancelled'), at=number(12))
    commit(service, 3, CLOCK + 'Schedule', clock=clock, item=node('task'), at=number(14))
    assert next_due(4, 11) == []
    scheduled = next_due(4, 12)
    commit(service, 4, CLOCK + 'Cancel', item=node('cancelled'))
    assert next_due(5, 12) == []
    commit(service, 5, CLOCK + 'Arm', auth=token('background_sync', 'write', 'system_sync'),
           clock=clock, item=node('alarm'), delay=number(6), message=dict(t='str', v='响铃'))
    remaining = next_due(6, 18)

    writer = token('user_write', 'write')
    result = apply(service, 6, CLOCK + 'Advance', auth=writer, clock=clock, delta=number(8))
    for at in (14, 16):
        assert result['status'] == 'suspended'
        barrier, = result['barriers']
        assert barrier['reason'] == 'checkpoint' and barrier['target_scope'] == 's'
        assert unpack_value(barrier['input_slice']) == {'at': at}
        # Neither the first boundary nor an intermediate resume publishes a revision.
        assert query(service, 6, CLOCK + 'Clock', clock=clock) == [{'now': 10}]
        assert next_due(6, 18) == remaining
        reply = dict(kind='barrier_replies', replies={barrier['task_id']: dict(t='bool', v=True)})
        result = service.resume('test', ResumeRequest(token=writer, continuation=result['continuation'],
                                                      payload=reply))

    assert result['status'] == 'committed' and result['revision'] == 7
    delivery, = result['deliveries']
    assert delivery['channel'] == 'alarm' and delivery['target_scope'] == 's'
    # NextDue alone cannot distinguish an inactive alarm from an overdue one.
    with pytest.raises(MeanwhileError) as inactive:
        apply(service, 7, CLOCK + 'Cancel', item=node('alarm'))
    assert inactive.value.code == ErrorCode.GUARD_REJECTED
    assert next_due(7, 18) == []
    return dict(scheduled=scheduled, remaining=remaining, alarm=unpack_value(delivery['payload']),
                clock=query(service, 7, CLOCK + 'Clock', clock=clock))


def test_standard_library_has_one_mw_source_per_rust_fixture():
    sources = sorted((ROOT / 'packs').glob('*/*/blueprint.mw'))
    fixtures = {p.stem: json.loads(p.read_text(encoding='utf8'))
                for p in (ROOT / 'schema/blueprints').glob('std.*.json')}
    docs = {d['pack']['id']: d for d in read_packs(ROOT / 'packs') if d['pack']['id'].startswith('std.')}
    assert {f'std.{p.parent.name}' for p in sources if p.parent.parent.name in ('std', 'rpg')} == set(docs)
    assert docs == fixtures


def test_stepped_clock_matches_documentation():
    path = ROOT / 'docs/v2/meanwhile_language.md'
    source, = re.findall(r'^```mw\n(pack std\.time_stepped @1\n.*?)^```$',
                         path.read_text(encoding='utf8'), re.MULTILINE | re.DOTALL)
    doc, summary = load_mw(path, source)
    original = parse_mw((ROOT / 'packs/std/time_stepped/blueprint.mw').read_text(encoding='utf8'))
    # This translation deliberately preserves even the expression spelling.
    assert doc == original
    assert summary == compile_blueprint([original])
    expected = run_clock(original)
    assert expected == dict(scheduled=[dict(item=node('cancelled')['v'], at=12)],
                            remaining=[dict(item=node('task')['v'], at=14)],
                            alarm=dict(at=16, message='响铃'), clock=[dict(now=18)])
    assert run_clock(doc) == expected


@pytest.fixture
def battle():
    path = Path(__file__).with_name('fixtures') / 'battle.mw'
    doc, summary = load_mw(path, path.read_text(encoding='utf8'))
    public = {'Battle', 'Cast', 'LastStand'}
    assert set(doc['actions']) == public
    assert set(summary.ops.actions) == {BATTLE + name for name in public}
    actors = {
        'dual': {BATTLE + 'Health': dict(hp=number(10)), BATTLE + 'Warrior': dict(strength=number(3)),
                 BATTLE + 'Mage': {}},
        'fighter': {BATTLE + 'Health': dict(hp=number(8)), BATTLE + 'Warrior': dict(strength=number(2))},
    }
    return workspace(doc, initial_nodes={'s': list(actors)}, initial_components={'s': actors})


def status(service, rev, actor):
    return query(service, rev, BATTLE + 'Status', actor=node(actor))


def test_explicit_component_selects_attack_on_dual_role_actor(battle):
    dual, fighter = node('dual'), node('fighter')
    commit(battle, 1, BATTLE + 'Battle', attacker=dual, target=fighter)
    assert status(battle, 2, 'fighter') == [{'hp': 5, 'alive': True}]
    commit(battle, 2, BATTLE + 'Cast', caster=dual, victim=fighter)
    assert status(battle, 3, 'fighter') == [{'hp': 0, 'alive': False}]
    with pytest.raises(MeanwhileError) as rejected:
        apply(battle, 3, BATTLE + 'Battle', attacker=dual, target=fighter)
    assert rejected.value.code == ErrorCode.GUARD_REJECTED
    assert status(battle, 3, 'dual') == [{'hp': 10, 'alive': True}]


def test_member_guard_sees_prior_write_and_rolls_back_caller(battle):
    # LastStand sets the living attacker to zero HP before calling Warrior.Attack.
    with pytest.raises(MeanwhileError) as rejected:
        apply(battle, 1, BATTLE + 'LastStand', attacker=node('dual'), target=node('fighter'))
    assert rejected.value.code == ErrorCode.GUARD_REJECTED and rejected.value.written is False
    assert status(battle, 1, 'dual') == [{'hp': 10, 'alive': True}]
    assert status(battle, 1, 'fighter') == [{'hp': 8, 'alive': True}]


def test_missing_mage_does_not_fall_back_to_warrior(battle):
    with pytest.raises(MeanwhileError) as rejected:
        apply(battle, 1, BATTLE + 'Cast', caster=node('fighter'), victim=node('dual'))
    assert rejected.value.code == ErrorCode.GUARD_REJECTED
    assert status(battle, 1, 'dual') == [{'hp': 10, 'alive': True}]


def test_member_is_not_a_public_command(battle):
    with pytest.raises(MeanwhileError) as missing:
        apply(battle, 1, BATTLE + 'Warrior.Attack', self=node('dual'), target=node('fighter'))
    assert missing.value.code == ErrorCode.NOT_FOUND
    assert status(battle, 1, 'fighter') == [{'hp': 8, 'alive': True}]
