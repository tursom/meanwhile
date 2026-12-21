"""Syntax, source diagnostics and safe expansion boundaries of .mw 0.2."""
import json

import pytest

from meanwhile.sdk import Blueprint, MwError, compile_blueprint, compile_mw, parse_mw


def test_precedence_escaping_positional_functions_and_forward_references():
    source = r'''pack test @1
    // The comment marker in a string is not a comment.
    view Values(n: int) {
        project {
            math: (n + 2) * 3 - (n - 1),
            test: not n == 1 or n > 0 and n < 10,
            label: "剑//鞘\n\"", ok: between(n, 3),
        }
    }
    fn between(z: int, a: int) -> bool { return a < z }
    '''
    doc = parse_mw(source)
    assert doc['views']['Values']['body'][0]['fields'] == {
        'math': '(n + 2) * 3 - (n - 1)', 'test': 'not n == 1 or n > 0 and n < 10',
        'label': r'"剑//鞘\n\""', 'ok': 'between(n, 3)',
    }
    between = doc['predicates']['between']
    assert between['params'] == {'p00000': 'int', 'p00001': 'int'}
    assert between['expr'] == '__mw_resultbetween(p00001 < p00000)'
    assert compile_mw(source) == compile_mw(source.replace(' * 3', '\n// note\n*3'))
    assert 'locations' not in json.loads(json.dumps(doc))


def test_component_chain_defaults_enums_and_transfer():
    source = '''pack example @1
    open enum Kind { "grain", "water", }
    component Item on node {
        parent: node, quantity: int = 0, kind: Kind = "grain",
        note: str? = null, tags: [Kind?] = ["water", null],
        check QuantityRange: quantity >= 0 and quantity <= 100
    }
    action Move(src: node, dst: node, n: int) requires write {
        guard src has Item and dst has Item
        transfer n from src to dst field Item.quantity
        set src:Item.parent:Item.note = "changed"
    }
    query Check(item: node) {
        project { n: item:Item.parent:Item.quantity }
    }'''
    doc = parse_mw(source)
    fields = doc['components']['Item']['fields']
    assert fields['note']['default'] is None and 'default' not in fields['parent']
    assert fields['tags'] == {'type': 'list(optional(Kind))', 'default': ['water', None]}
    move, update = doc['actions']['Move']['body']
    assert move == {'op': 'transfer', 'amount': 'n', 'from': 'src', 'to': 'dst',
                    'component': 'Item', 'field': 'quantity'}
    assert update['target'] == 'get(src, Item.parent)'
    assert doc['queries']['Check']['body'][0]['fields']['n'] == 'get(get(item, Item.parent), Item.quantity)'
    compile_mw(source)
    compile_mw('pack more @1 use example @1 extend enum example::Kind { "fruit" }', dependencies=[doc])


def test_dependency_function_uses_declared_order_and_requires_a_positional_signature():
    base = parse_mw('pack test.base @1 fn smaller(right: int, left: int) -> bool { return left < right }')
    source = '''pack other @1 use test.base @1
    view IsSmall(x: int) { project { ok: test.base::smaller(3, x) } }'''
    assert parse_mw(source)['views']['IsSmall']['body'][0]['fields']['ok'] == 'test.base.smaller(3, x)'
    compile_mw(source, dependencies=[base])
    with pytest.raises(MwError, match='smaller expects 2'):
        compile_mw(source.replace('3, x', 'x'), dependencies=[base])
    # A raw named map cannot tell us whether left or right was declared first.
    raw = Blueprint('test.base').predicate('smaller', params={'right': 'int', 'left': 'int'}, expr='left < right')
    with pytest.raises(MwError, match='positional parameter order'):
        compile_mw(source, dependencies=[raw])


def test_native_error_mapped_to_source_expression():
    source = '''pack bad @1
component C on node { count: int }
action Write(item: node) requires write {
    patch item:C {
        count: true
    }
}'''
    with pytest.raises(MwError, match=r'bad.mw:5:16: .*actions.Write.body.0.fields.count') as exc:
        compile_mw(source, filename='bad.mw')
    assert exc.value.line == 5 and exc.value.col == 16


@pytest.mark.parametrize(('bad', 'error'), [
    ('component A on node { a: int, a: int }', 'duplicate.*first at'),
    ('view Q() {project {x: 1, x: 2}}', 'duplicate field'),
    ('component A on node { x: str = "oops }', 'unterminated'),
    ('fn p() -> bool { return true \\\n or false }', 'unexpected character'),
    ('component A on node { x: int = 1.2 }', 'expected'),
    ('component A on node { x: int = 9223372036854775808 }', 'integer'),
    ('component A on node { a: int?? }', 'expected'),
    ('action A() {}', 'requires'),
    ('action A() requires write { check true guard true }', 'guard must precede'),
    ('action A(x: node) requires write { for node in x -> Link scan 2 {} }', 'limit'),
    ('view A() { set actor:Health.hp = 2 }', 'project'),
    ('view A() { project { v: 1 < 2 == true } }', 'chained comparison'),
    ('view A() { project { v: match { true => 1 } } }', 'final _'),
    ('view A() { project { v: match { _ => 0, true => 1 } } }', 'wildcard must be last'),
    ('view A() { project { v: match 1 { 1 | 2 => 1, 2 => 0, _ => 3 } } }', 'duplicate match pattern'),
    ('fn f(x: int) -> bool { return true } view Q(){project { ok: f() }}', 'expects 1'),
    ('action A(self: node) requires write {}', 'reserved parameter'),
    ('component A on node {} fn x() on A -> int { set self:A.z = 1 }', 'return'),
    ('component A on node {x: int} fn x() on A -> int { return 1 }', 'conflicts with field'),
    ('fn x() on node -> bool { return true }', 'base type'),
    ('action Act() on Missing requires write {}', 'unknown local component'),
    ('view A() { project { bad: __mw_0() } }', 'not a source function'),
])
def test_syntax_errors(bad, error):
    with pytest.raises(MwError, match=error):
        parse_mw('pack bad @1\n' + bad)


@pytest.mark.parametrize(('legacy', 'error'), [
    ('predicate f(x: int) = x > 0', 'use fn'),
    ('component A on node {} capability Present = self has A', 'use fn'),
    ('component A on node {} property x on A -> int { return 1 }', 'use fn'),
    ('fn f(x: int) -> int { return x } view Q() { project { n: f(x: 1) } }', 'positional'),
    ('fn f(x: int) -> int { return x } view Q() { project { n: f(x: 1, x: 2) } }', 'positional'),
    ('use other @1 view Q() { project { n: other::f(x: 1) } }', 'positional'),
    ('view Q() { project { n: choose(true, 1, 0) } }', 'use match'),
])
def test_old_declarations_and_calls_suggest_their_replacements(legacy, error):
    with pytest.raises(MwError, match=error):
        parse_mw('pack bad @1\n' + legacy)


MEMBERS = '''pack p @1
component A on node { n: int, owner: node }
fn double() on A -> int { return self:A.n * 2 }
fn positive(i: int) on A -> bool { return i > 0 }
action Change(i: int) on A requires write {
    guard self:A.positive(i)
    set self:A.n = i
}
'''


@pytest.mark.parametrize(('body', 'error'), [
    ('call x.Change(1)', 'component access'),
    ('x:A.Change(1)', 'actions require call'),
    ('check x:A.Change(1)', 'got action'),
    ('call x:A.positive(1)', 'got fn'),
    ('call x:A.Change()', 'expects 1'),
    ('set x:A.double = 2', 'not a writable field'),
    ('patch x:A { double: 1 }', 'not a writable field'),
    ('call x:A.Change(x:A.n)', 'stable arguments'),
    ('call x:A.owner:A.Change(1)', 'stable arguments'),
    ('check x:A.positive(1)', 'guard the receiver'),
])
def test_invalid_member_use(body, error):
    with pytest.raises(MwError, match=error):
        parse_mw(MEMBERS + 'action Test(x: node) requires write { ' + body + ' }')


@pytest.mark.parametrize('body', ['check x:A.double > 0', 'check x:A.n() > 0', 'set x:A.double() = 2'])
def test_fields_and_zero_argument_functions_are_distinct(body):
    with pytest.raises(MwError):
        parse_mw(MEMBERS + 'action Test(x: node) requires write { ' + body + ' }')


def test_member_presence_and_call_site_guards():
    source = MEMBERS + '''
    action Outer(x: node) requires write {
        guard x has A and x:A.positive(1)
        set x:A.n = 2
        call x:A.Change(3)
    }
    view Positive(x: node) { project where x has A { ok: x:A.positive(7) } }
    '''
    compile_mw(source)
    outer = parse_mw(source)['actions']['Outer']
    assert len(outer['guards']) == 1
    assert [s['op'] for s in outer['body']] == ['set_field', 'guard', 'guard', 'set_field']
    assert outer['body'][-1]['target'] == 'x' and outer['body'][-1]['value'] == '3'


def test_cross_permission_recursion_and_capture_are_rejected():
    with pytest.raises(MwError, match='same permission'):
        parse_mw(MEMBERS + 'action Start(x: node) requires author { call x:A.Change(1) }')
    with pytest.raises(MwError, match='recursive'):
        parse_mw(MEMBERS + '''action One() on A requires write { call self:A.Two() }
                           action Two() on A requires write { call self:A.One() }''')
    with pytest.raises(MwError, match='unbound member variable'):
        parse_mw(MEMBERS + '''action Capture() on A requires write { set self:A.n = secret }
                           action Run(x: node, secret: int) requires write { call x:A.Capture() }''')


def test_native_checks_member_argument_and_return_types():
    with pytest.raises(MwError, match='expected Int'):
        compile_mw(MEMBERS + 'action Run(x: node) requires write { call x:A.Change(false) }')
    with pytest.raises(MwError, match='expected Bool'):
        compile_mw(MEMBERS.replace('double() on A -> int', 'double() on A -> bool'))


def test_unreferenced_actions_checked_but_not_published():
    assert 'actions' not in parse_mw(MEMBERS)
    assert not compile_mw(MEMBERS).ops.actions
    with pytest.raises(MwError, match='expected Int'):
        compile_mw(MEMBERS.replace('set self:A.n = i', 'set self:A.n = false'))


def test_colon_in_function_argument_is_component_selection():
    source = MEMBERS + '''fn Present(subject: node) -> bool { return subject has A }
    fn valid(owner: node) -> bool { return owner has A }
    view Check(x: node) {
        project { a: Present(x:A.owner), b: valid(x:A.owner) }
    }'''
    assert parse_mw(source)['views']['Check']['body'][0]['fields'] == {
        'a': 'Present(get(x, A.owner))', 'b': 'valid(get(x, A.owner))'}
    compile_mw(source)


def test_excessive_nesting_is_a_diagnostic():
    source = 'pack p @1 view Q() { project { x: ' + '(' * 1500 + '1' + ')' * 1500 + ' } }'
    with pytest.raises(MwError, match='nesting limit'):
        parse_mw(source)


def test_scope_facets_claims_and_graph_limits_are_distinct():
    source = '''pack trail @1
    facet notes ordinary { text: str? = null }
    facet keys privileged { generation: int }
    component Path on edge indexed { open: bool }
    component Place on node {}
    action Walk(origin: node, end: node) requires write {
        claim end path visits.today
        for node in origin <-> Path via edge:Path.open where node has Place depth 2 limit 20 {
            deliver trail.visited { place: node }
        }
    }'''
    doc = parse_mw(source)
    assert doc['scope_facets']['keys']['privileged'] is True
    assert doc['scope_facets']['notes']['privileged'] is False
    claim, loop = doc['actions']['Walk']['body']
    assert claim == {'op': 'claim', 'target': 'end', 'path': ['visits', 'today']}
    assert loop['limit'] == 20
    assert loop['graph'] == dict(op='traverse', direction='both', edge_filter={'primary_comp': 'Path'},
                                 edge_guard='get(edge, Path.open)', node_filter='has(node, Place)', max_depth=2)
    assert loop['body'][0]['channel'] == 'trail.visited'
    compile_mw(source)
    with pytest.raises(MwError, match='facet requires'):
        parse_mw(source.replace('keys privileged', 'keys'))
    with pytest.raises(MwError, match='shadow'):
        parse_mw(source.replace('claim end path visits.today', 'step origin:Clock.now to 1 using due limit 1 {}'))


def test_expression_layout_grouping_and_quotes_are_normalized():
    source = r'''pack labels @1
    component Label on node { name: str = 'it\'s "ok"' }
    fn tag(x: int) -> str {
        return match {
            ((x == 1) // first case
                or (x == 2)) => 'it\'s "好"',
            _ => 'other\\path\n\r\t',
        }
    }
    '''
    expected = r'''choose(p00000 == 1 or p00000 == 2, "it's \"好\"", "other\\path\n\r\t")'''
    doc = parse_mw(source)
    assert doc['components']['Label']['fields']['name']['default'] == '''it's "ok"'''
    assert doc['predicates']['tag']['expr'] == f'__mw_resulttag({expected})'
    compact = r'''match { x == 1 or x == 2 => "it's \"好\"", _ => "other\\path\n\r\t" } }'''
    assert parse_mw(source.partition('match')[0] + compact) == doc
    assert parse_mw(source.replace('\n', '\r\n')) == doc
    compile_mw(source)


def test_native_digest_is_shared_by_mw_and_raw_sdk_expressions():
    source = '''pack labels @1
    fn label(x: int) -> str { return match { x > 0 => "a b", _ => "other" } }
    '''
    # The wire format uses a typed identity for the result and still accepts choose.
    sdk = Blueprint('labels').predicate('__mw_resultlabel', params={'value': 'str'}, expr='value')
    sdk.predicate('label', params={'p00000': 'int'},
                  expr="__mw_resultlabel(choose( (p00000>0),\n  'a b', ('other')))")
    assert sdk.document() != parse_mw(source)
    assert compile_blueprint([sdk]).pack_digest == compile_mw(source).pack_digest
    assert compile_mw(source.replace('a b', 'ab')).pack_digest != sdk.compile().pack_digest


def test_normalized_parentheses_preserve_precedence_and_associativity():
    source = '''pack grouping @1
    component C on node {}
    view Values(x: int, y: int, z: int, item: node) {
        project {
            math: ((x * y) + (z / (x * y))),
            neg: (-(x + y)) - (y - z),
            compare: ((x < y) == (y < z)),
            logic: (not (x == y or y == z)) and ((item lacks C) == false),
        }
    }'''
    assert parse_mw(source)['views']['Values']['body'][0]['fields'] == {
        'math': 'x * y + z / (x * y)',
        'neg': '-(x + y) - (y - z)',
        'compare': '(x < y) == (y < z)',
        'logic': 'not (x == y or y == z) and (not has(item, C)) == false',
    }
    compile_mw(source)
