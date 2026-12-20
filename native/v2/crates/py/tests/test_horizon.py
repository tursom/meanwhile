"""Horizon reads through the real private manage protocol, using synthetic graphs."""
import msgpack
import pytest

import meanwhile_v2 as native
from meanwhile.contracts import ApplyRequest, AuthorityToken, BudgetLimit, ScopeGrant


def document(**sections):
    return {'format': 'meanwhile.blueprint/2', 'pack': {'id': 'demo', 'version': 1}, **sections}


def store(doc, *, dependencies=(), **initial):
    return native.open_store('memory:', msgpack.packb({
        'docs': [*dependencies, doc], 'roots': ['demo'], **initial,
    }))


def authority(perms=('read', 'write'), **restrictions):
    grant = ScopeGrant(perms=list(perms), **restrictions)
    return AuthorityToken(principal='reader', purpose='user_query', auth_epoch=1,
                          scope_grants={'s': grant}).model_dump()


def evaluate(db, *, token=None, op=None, at=None, lock=None, **args):
    kind = 'horizon' if op is None else 'affordance'
    if op is not None:
        args['op'] = op
    args['token'] = authority() if token is None else token
    packet = {'cmd': 'blueprint_' + kind, 'branch': 'main', 'at': at,
              'expected_lock_id': lock, kind: args}
    return msgpack.unpackb(native.manage(db, msgpack.packb(packet)))


def error(code, db, **args):
    with pytest.raises(native.MeanwhileNativeError) as exc:
        evaluate(db, **args)
    assert exc.value.code == code and exc.value.written is False
    return exc.value.detail


def action(perm='write', **fields):
    return {'required_perm': perm, 'body': [], **fields}


def project(**fields):
    return {'op': 'project', 'fields': fields}


def node(name):
    return {'t': 'ref', 'v': {'origin': 'persistent', 'scope': 's',
                              'id': {'kind': 'node', 'id': name}}}


def test_hidden_component_indistinguishable_from_absent_including_graph_and_detail():
    when = 'get(subject, Secret.flag)'
    doc = document(
        components={'Public': {'target': 'node', 'fields': {}},
                    'Secret': {'target': 'node', 'fields': {'flag': {'type': 'bool'}}}},
        guide={'focus': {'subject': {'type': 'ref(node)', 'default': 'root'},
                         'choice': {'type': 'int', 'from_query': 'Future'}},
               'notes': [{'text': 'public'}, {'text': 'future note', 'when': when},
                         {'text': 'future existence', 'when': 'has(subject, Secret)'}],
               'lenses': {'future': {'when': when, 'views': ['Future']}},
               'entry': ['Future', 'NeedsChoice']},
        views={'Future': {'params': {'subject': 'ref(node)'}, 'guide': {'when': when},
                          'body': [project(flag=when)]},
               'NeedsChoice': {'params': {'choice': 'int'}, 'guide': {'when': when}, 'body': []}},
        actions={'Reveal': action(guide={'when': when, 'alias': 'reveal', 'label': 'future action',
                                         'when_blocked': 'wait', 'after': 'future after',
                                         'params': {'payload': 'future hint'}},
                                  params={'payload': 'str'}),
                 'Fallback': action(params={'subject': 'ref(node)'}, guards=[when]),
                 'Common': action()})
    info = msgpack.unpackb(native.compile_blueprint(msgpack.packb([doc])), strict_map_key=False)
    secret = info['schemas']['demo.Secret']['id']

    def graph(flag):
        comps = {'demo.Public': {}}
        if flag is not None:
            comps['demo.Secret'] = {'flag': {'t': 'bool', 'v': flag}}
        return store(doc, initial_nodes={'s': ['root']}, initial_components={'s': {'root': comps}})

    absent, off, on = graph(None), graph(False), graph(True)
    hidden = authority(hidden_comps=[secret])
    frame = evaluate(on, token=hidden)
    assert frame == evaluate(off, token=hidden) == evaluate(absent, token=hidden)
    assert frame['notes'] == ['public']
    assert frame['lenses'] == frame['views'] == frame['skipped_views'] == []
    assert frame['focus']['unresolved'][0]['candidates'] == []
    assert [a['op'] for a in frame['affordances']] == ['demo.Common']
    assert frame['graph']['node_comps'] == ['demo.Public']
    assert 'future' not in str(frame).lower() and 'Secret' not in str(frame)
    assert error('NOT_FOUND', on, token=hidden, lens='future') == error('NOT_FOUND', on, token=hidden, lens='unknown')
    blocked = evaluate(on, token=hidden, op='reveal')
    assert blocked == evaluate(absent, token=hidden, op='demo.Reveal')
    assert not blocked['available'] and blocked['blocked_reason'] == 'wait'
    assert not blocked['params'] and 'future' not in str(blocked)
    redacted = authority(redacted_fields={secret: ['flag']})
    assert evaluate(on, token=redacted) == evaluate(off, token=redacted)
    assert evaluate(on, token=redacted, op='reveal') == blocked
    assert 'future note' not in evaluate(on, token=redacted)['notes']
    unlocked = evaluate(on)
    assert unlocked['notes'] == ['public', 'future note', 'future existence']
    assert unlocked['focus']['unresolved'][0]['candidates'] == unlocked['views'][0]['data']['v']
    assert unlocked['skipped_views'] == [{'op': 'demo.NeedsChoice', 'missing_focus': ['choice']}]
    assert evaluate(on, op='reveal')['available']
    assert evaluate(on, lens='future')['views'][0]['op'] == 'demo.Future'
    state = msgpack.unpackb(native.manage(on, msgpack.packb({'cmd': 'blueprint_state', 'branch': 'main'})))
    assert state['docs'][0]['actions']['Reveal']['guide']['after'] == 'future after'


def test_focus_roots_bindings_lens_and_parameter_contract():
    base = {'format': 'meanwhile.blueprint/2', 'pack': {'id': 'base', 'version': 1},
            'guide': {'title': 'base', 'focus': {'who': {'type': 'ref(node)', 'default': 'a'}},
                      'notes': [{'text': 'base note'}]}}
    doc = document(
        requires=[base['pack']], enums={'State': {'values': ['low', 'high']}},
        components={'Meter': {'target': 'node', 'fields': {'amount': {'type': 'int', 'min': 1, 'max': 5}}}},
        guide={'title': 'root', 'role': 'observer', 'rules': ['check'],
               'focus': {'who': {'type': 'ref(node)', 'default': 'b'},
                         'extra': {'type': 'optional(str)'}, 'enabled': {'type': 'bool', 'default': True}},
               'notes': [{'text': 'empty', 'when': 'not has(who, Meter)'}],
               'entry': ['Echo'], 'lenses': {'more': {'label': 'More', 'views': ['Empty'], 'when': 'enabled'}}},
        queries={'Echo': {'params': {'target': 'ref(node)'},
                          'guide': {'bind': {'target': 'who'}, 'alias': 'echo', 'fields': {'v': 'Value'}},
                          'body': [project(v='target')]},
                 'Empty': {'guide': {'hide_empty': True}, 'body': []}},
        actions={'Edit': action('author', params={'item': 'ref(node)', 'amount': 'int',
                                                 'state': 'State', 'extra': 'optional(str)'},
                                guide={'alias': 'edit', 'bind': {'item': 'who'}, 'params': {'amount': 'Amount'},
                                       'when': 'enabled', 'confirm': False},
                                body=[{'op': 'patch', 'target': 'item', 'component': 'Meter', 'fields': {'amount': 'amount'}}]),
                 'Approval': action('approve', guide={'lens': 'more', 'confirm': True}),
                 'Internal': action('system_sync'), 'Guarded': action(params={'enabled': 'bool', 'x': 'int'},
                                                                     guards=['enabled', 'x > 1'])})
    db = store(doc, dependencies=[base], initial_nodes={'s': ['a', 'b'], 'private': ['secret']})
    frame = evaluate(db)
    assert frame['identity'] == {'title': 'root', 'role': 'observer', 'rules': ['check']}
    assert frame['notes'] == ['empty', 'base note']
    assert frame['focus']['bindings']['extra'] == {'t': 'null'}
    assert frame['focus']['bindings']['who'] == node('b')
    assert frame['graph'] is None
    assert frame['views'][0]['data']['v'][0]['v']['v'] == node('b')
    assert frame['views'][0]['fields'] == {'v': 'Value'}
    edit, guarded = frame['affordances']
    assert guarded['op'] == 'demo.Guarded'
    assert edit['bound_args'] == ['extra', 'item'] and edit['missing_params'] == ['amount', 'state']
    assert edit['confirm_required'] and not edit['perm_ready']
    info = evaluate(db, op='edit', focus={'who': 's:a'})
    assert info == evaluate(db, op='demo.Edit', focus={'who': node('a')})
    assert info['scope'] == 's' and info['confirm_required'] and not info['perm_ready']
    params = {p['name']: p for p in info['params']}
    assert params['item']['bound_value'] == node('a')
    assert params['amount']['min'] == 1 and params['amount']['max'] == 5
    assert params['amount']['description'] == 'Amount' and not params['extra']['required']
    assert params['state']['enum_values'] == ['high', 'low']
    assert evaluate(db, op='edit', token=authority(['read', 'author']))['perm_ready']
    assert evaluate(db, focus={'enabled': False})['affordances'] == []
    assert not evaluate(db, op='edit', focus={'enabled': False})['available']
    more = evaluate(db, lens='more', token=authority(['read', 'approve']), include_graph=True)
    assert more['lens']['label'] == 'More' and more['views'][0]['empty']
    assert more['affordances'][0]['op'] == 'demo.Approval' and more['affordances'][0]['perm_ready']
    assert more['affordances'][0]['confirm_required']
    assert [n['id'] for n in more['graph']['nodes']] == [node('b')['v']]
    assert evaluate(db, focus={'who': 'private:secret'}) == evaluate(db, focus={'who': 'private:missing'})
    assert 'private' not in str(evaluate(db, focus={'who': 'private:secret'}))
    error('NOT_FOUND', db, op='demo.Internal')
    error('NOT_FOUND', db, lens='more', focus={'enabled': False})
    error('SCHEMA_INVALID', db, focus={'enabled': 'true'})
    error('SCHEMA_INVALID', db, focus={'unknown': 'a'})
    error('UNAUTHORIZED', db, default_scope='private')
    error('UNAUTHORIZED', db, token=authority(['write']))
    assert frame == evaluate(db, at=frame['revision'], lock=frame['lock_id'])
    error('VERSION_CONFLICT', db, lock='stale')


def test_unguided_fallback_only_readable_seeds_edges_and_actions():
    doc = document(components={'Link': {'target': 'edge', 'edge_index': True, 'fields': {}},
                               'Hidden': {'target': 'node', 'fields': {}}},
                   actions={'Public': action(), 'Private': action('author'), 'Sync': action('system_sync'),
                            'FalseGuard': action(guards=['false'])})
    summary = msgpack.unpackb(native.compile_blueprint(msgpack.packb([doc])), strict_map_key=False)
    token = authority(hidden_comps=[summary['schemas']['demo.Hidden']['id']])
    nodes = [f'n{i:02d}' for i in range(25)]
    edges = {f'e{i:02d}': {'src': 'n00', 'dst': 'n01', 'components': {'demo.Link': {}}} for i in range(45)}
    db = store(doc, initial_nodes={'s': ['aaa', *nodes], 'denied': ['secret']},
               initial_components={'s': {'aaa': {'demo.Hidden': {}}}},
               initial_edges={'s': {**edges, 'aaa': {'src': 'aaa', 'dst': 'n00', 'components': {'demo.Link': {}}}}})
    frame = evaluate(db, token=token, budget=BudgetLimit(max_nodes=20).model_dump())
    assert [a['op'] for a in frame['affordances']] == ['demo.Public']
    error('NOT_FOUND', db, token=token, op='demo.Private')
    graph = frame['graph']
    assert graph['truncated'] and len(graph['edges']) == 40
    assert [n['id'] for n in graph['nodes']] == [node(n)['v'] for n in nodes[:20]]
    assert 'aaa' not in str(frame) and 'secret' not in str(frame)
    error('BUDGET_EXCEEDED', db, token=token, budget=BudgetLimit(max_nodes=19).model_dump())
    error('BUDGET_EXCEEDED', db, token=token, budget=BudgetLimit(max_scans=20).model_dump())


def test_shared_meter_and_unavailable_queries_do_not_suspend():
    doc = document(guide={'entry': ['A', 'B'], 'notes': [{'text': 'ok', 'when': 'true'}]},
                   queries={'A': {'body': [project(n='1')]}, 'B': {'body': [project(n='2')]}},
                   actions={'Go': action(guide={'when': 'true'})})
    db = store(doc)
    # Each literal is LoadConst + Return. Neither view nor the final action
    # may reset the meter; repeated requests must nevertheless be independent.
    for n in (0, 3, 5, 7):
        error('BUDGET_EXCEEDED', db, budget=BudgetLimit(max_vm_ops=n).model_dump())
    assert len(evaluate(db, budget=BudgetLimit(max_vm_ops=8).model_dump())['views']) == 2
    error('BUDGET_EXCEEDED', db, op='demo.Go', budget=BudgetLimit(max_vm_ops=1).model_dump())
    doc['queries']['B']['body'] = [{'op': 'expand_overlay', 'evidence_ref': '"locator"'}]
    frame = evaluate(store(doc))
    assert not frame['views'][1]['complete'] and frame['views'][1]['degraded'] == 'overlay_unavailable'
    assert 'continuation' not in str(frame)


def test_candidates_limited_on_authorized_snapshot_and_historical_revision():
    doc = document(
        components={'Entry': {'target': 'node', 'fields': {'rank': {'type': 'int'}}}},
        indexes={'by_rank': {'target': 'Entry', 'order_by': ['rank', 'entity_id']}},
        guide={'focus': {'item': {'type': 'ref(node)', 'from_query': 'List'}}, 'entry': ['Show']},
        queries={'List': {'body': [{'op': 'index_range', 'index': 'by_rank', 'limit': 100}]},
                 'Show': {'params': {'item': 'ref(node)'}, 'body': [project(rank='get(item, Entry.rank)')]}},
        actions={'Add': action(params={'item': 'ref(node)', 'rank': 'int'}, body=[
            {'op': 'patch', 'target': 'item', 'component': 'Entry', 'fields': {'rank': 'rank'}}])})
    names = [f'n{i:02d}' for i in range(25)]
    db = store(doc, initial_nodes={'s': names})
    before = evaluate(db)
    assert before['focus']['unresolved'][0]['candidates'] == []
    commands = [{'action': 'demo.Add', 'scope': 's', 'args': {'item': node(n), 'rank': {'t': 'int', 'v': i}}}
                for i, n in enumerate(names)]
    req = ApplyRequest(expected_rev=before['revision'], token={**authority(), 'purpose': 'user_write'},
                       batch={'request_id': 'populate', 'commands': commands})
    committed = msgpack.unpackb(native.apply(db, msgpack.packb(req.model_dump())))
    frame = evaluate(db)
    assert frame['revision'] == frame['graph']['revision'] == committed['revision']
    assert frame['focus']['unresolved'][0]['candidates'] == [node(n) for n in names[:20]]
    assert evaluate(db, at=before['revision']) == before
    assert evaluate(db, focus={'item': 'n24'})['views'][0]['data']['v'][0]['v']['rank']['v'] == 24
    schema = msgpack.unpackb(native.compile_blueprint(msgpack.packb([doc])), strict_map_key=False)
    hidden = authority(hidden_comps=[schema['schemas']['demo.Entry']['id']])
    filtered = evaluate(db, token=hidden, budget=BudgetLimit(max_scans=0, max_nodes=0).model_dump())
    assert filtered['focus']['unresolved'][0]['candidates'] == filtered['graph']['nodes'] == []


def test_one_hop_from_focus_does_not_expand_neighbor_or_denied_endpoints():
    doc = document(guide={'focus': {'origin': {'type': 'ref(node)', 'default': 'a'}}},
                   components={'Link': {'target': 'edge', 'edge_index': True,
                                        'fields': {'tag': {'type': 'str', 'default': 'ok'}}},
                               'Label': {'target': 'node', 'fields': {'tag': {'type': 'str'}}}})
    labels = {n: {'demo.Label': {'tag': {'t': 'str', 'v': 'hidden' if n == 'd' else 'ok'}}}
              for n in 'abcd'}
    edges = {pair: {'src': pair[0], 'dst': pair[1], 'components': {'demo.Link': {}}}
             for pair in ['ab', 'bc', 'ad']}
    db = store(doc, initial_nodes={'s': list('abcd')}, initial_components={'s': labels}, initial_edges={'s': edges})
    graph = evaluate(db)['graph']
    assert [n['id'] for n in graph['nodes']] == [node(n)['v'] for n in 'abd']
    token = authority(allowed_tags={'tag': ['ok']})
    # The edge itself is readable, but the 'd' endpoint is not. Its edge must
    # neither consume the scan budget nor cause a truncation signal.
    restricted = evaluate(db, token=token, budget=BudgetLimit(max_scans=2).model_dump())['graph']
    assert [n['id'] for n in restricted['nodes']] == [node(n)['v'] for n in 'ab']
    assert len(restricted['edges']) == 1 and not restricted['truncated']
