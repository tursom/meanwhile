"""Drive the shipped story guides against a fresh listener and private mw sessions."""
import pytest

from meanwhile.server.testing_story import unpack


@pytest.fixture
def mw(mw_client):
    return mw_client('table', 'author', 'manage')


def aliases(frame):
    return {a['alias'] for a in frame['affordances'] if a['alias']}


def perform(mw, *args, confirm=False):
    result = mw('act', *args)
    before = result.get('preview', result)['revision']
    if confirm:
        mw('commit', error='--confirm')
    receipt = mw('commit', *(['--confirm'] if confirm else []))
    assert receipt['revision'] == before + 1
    return receipt


def test_harbor_progressive_disclosure_and_ending(mw):
    created = mw('create', 'table', '--pack', 'story.harbor', '--node', 'main:investigator')
    first = mw('look')
    assert first['coordinate']['revision'] == created['revision']
    assert aliases(first) == {'start'} and '尚未初始化' in first['notes'][0]
    assert first['affordances'][0]['confirm_required'] and not first['affordances'][0]['perm_ready']
    assert 'MW_AUTHOR_TOKEN' in mw('look', human=True)
    assert not first['views'] and 'InspectEnvelope' not in str(first) and '船票' not in str(first)
    assert not mw('act', 'spot', '--info')['available']
    perform(mw, 'start', 'name=许砚', 'spot=0', confirm=True)
    unopened = mw('look')
    assert aliases(unopened) == {'letter'}
    assert [v['alias'] for v in unopened['views']] == ['bench']
    assert '船票' not in str(unopened) and '剪片' not in str(unopened)
    mw('act', 'letter')
    diff = mw('commit', human=True)
    assert '[~] 进度: 未拆 -> 待验' in diff and '夹层里有半张船票' in diff
    assert aliases(mw('look')) == {'spot', 'rub'}
    # With a target of zero the missed check is deterministic without fixing any die roll.
    missed = perform(mw, 'spot', 'check_id=first')['horizon']
    assert aliases(missed) == {'rub'} and '第七张从背面' not in str(missed)
    assert not unpack(mw('lens', 'checks')['views'][0]['data'])[0]['success']
    mw('lens', 'entry')
    assert aliases(perform(mw, 'rub')['horizon']) == {'proof'}
    assert aliases(perform(mw, 'proof', 'check_id=second')['horizon']) == {'test', 'retrieve', 'cut'}
    perform(mw, 'test', 'porthole_number=5', 'water_used=海水')
    assert unpack(mw('query', 'prints')['data'])[0]['cabin_number'] == 2
    end = perform(mw, 'retrieve', 'porthole_number=5', confirm=True)['horizon']
    assert not end['affordances']
    assert unpack(mw('query', 'outcome')['data'])[0]['decision'] == '接人'
    assert aliases(mw('look', '--at', str(created['revision']))) == {'start'}


def test_nightbus_personal_notes_and_location_lenses(mw):
    mw('create', 'table', '--pack', 'story.nightbus', '--node', 'main:ward', '--node', 'main:passenger',
       '--node', 'main:p2')
    assert aliases(mw('look')) == {'station'}
    perform(mw, 'station', confirm=True)
    assert aliases(mw('look')) == {'wake'}
    perform(mw, 'wake', 'name=林', 'skill=修表', 'promise=送信', 'gesture=抬手', confirm=True)
    perform(mw, 'note', 'note_id=n1', 'section=environment', 'kind=observation', 'text=门槽有干灰')
    journal = mw('lens', 'journal')
    assert unpack(journal['views'][-1]['data'])[0]['text'] == '门槽有干灰'
    mw('lens', 'entry')
    other = mw('focus', 'passenger=p2')
    assert '门槽有干灰' not in str(other) and aliases(other) == {'wake'}
    assert 'garden' not in {lens['id'] for lens in mw('focus', '--clear', 'passenger')['lenses']}
    perform(mw, 'std.spatial.Open', 'door=sliding')
    for via, place in [('sliding', 'hall'), ('greenhouse', 'nursery')]:
        perform(mw, 'std.spatial.Move', 'actor=passenger', f'via={via}', f'destination={place}')
    garden = mw('lens', 'garden')
    assert 'cycle' in aliases(garden) and 'signals' not in {lens['id'] for lens in garden['lenses']}
    after = perform(mw, 'cycle', 'setup=dark_sky')['horizon']
    assert unpack(after['views'][0]['data']) == [{'cycles': 1, 'nutrient': 26}]
    mw('lens', 'entry')
    perform(mw, 'std.spatial.Move', 'actor=passenger', 'via=steps', 'destination=skylight')
    signals = mw('lens', 'signals')
    assert 'wait' in aliases(signals) and 'garden' not in {lens['id'] for lens in signals['lenses']}
    assert sum(bool(r['pattern']) for r in unpack(signals['views'][0]['data'])) == 2
    received = perform(mw, 'wait', 'clock_ns=2000000000')['horizon']
    assert all(r['pattern'] for r in unpack(received['views'][0]['data']))
    mw('lens', 'map')
    perform(mw, 'expand', 'origin=platform', 'place_id=tower', 'route_id=path', 'name=钟楼', 'note=旧站', 'open=true')
    assert 'tower' in {r['place'] for r in unpack(mw('query', 'map')['data'])}
    mw('lens', 'entry')
    perform(mw, 'register', 'destination=钟楼', 'contact_tomorrow=同伴', confirm=True)
    assert unpack(mw('query', 'stub')['data'])[0]['destination'] == '钟楼'
