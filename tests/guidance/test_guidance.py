"""Fixed, synthetic projections; no account, file-backed saves or live service."""

from dataclasses import replace
import json
from unittest import TestCase
from unittest.mock import patch

from meanwhile.apps.story.teaching import catalog, context_guide, help_guide, preview_guide, query_guide
from meanwhile.apps.story.teaching.adapter import guide, request
from meanwhile.apps.story.teaching.plan import context_plan, help_plan
from meanwhile.contracts.prompts import render


ACTOR = dict(capabilities=['spatial.Located', 'inventory.Carrier', 'economy.Wallet'],
             spatial={'scene': 'shop'}, inventory=['private_book'], cash=50)
LOCAL = dict(controlled_id='traveler', characters={'traveler': ACTOR})
REMOTE = dict(controlled_id='traveler', characters={'traveler': {'capabilities': ['perception.Network']}})
VERSION = '0123456789abcdef'
OK = dict(version=VERSION, valid=True, outcomes=[])
SIM = dict(status='dry_run_ok', target_time=4, actual_end_time=4, director={})
SOURCE = dict(task_id='first', kind='source_match', projection={'text': 'private_source', 'action_id': 'brew'},
              reply={'action_id': 'brew', 'source_matches': True})
BUILDING = dict(protocol='building/1', path='review', requests=[SOURCE])
CHOICE = dict(reason='private_reason', choices=['private_choice'])
FACET = dict(space='graph', clock='demo.Night', pending=[])


def text(result):
    return result['decision'] + ''.join(c['text'] for c in result['constraints'])


class Guidance(TestCase):
    def test_fixed_contexts(self):
        for mode, budget in [('full', 450), ('turn', 120), ('delta', 120)]:
            args = dict(mode=mode, flags={'resources'}, metadata={})
            result = context_guide(LOCAL, **args)
            self.assertEqual(result['format'], 'guide/1')
            self.assertNotIn('target', result)
            self.assertLessEqual(len(text(result)), budget)
            self.assertIn('traveler', text(result))
            self.assertEqual(context_guide(dict(LOCAL, turn={'input': '【导演】'}, lore='private'), **args), result)
            if mode == 'full':
                self.assertIn('零分钟也会写入', text(result))
                self.assertEqual(result['next'], {'op': 'commit', 'requires': ['same_base']})
                self.assertEqual(json.loads(result['decision'].splitlines()[1]),
                                 {'input': '等一分钟', 'narration': '雨声渐弱。', 'minutes': 1})
            else:
                self.assertNotIn('"minutes"', text(result))
                self.assertEqual(result['next']['op'], 'help')
        self.assertIn('removed', text(result))

    def test_context_specials_survive_budget(self):
        flags = set('director rulesets resources speech recognition layered matters relevant author waiting'.split())
        metadata = {'building': {'protocol': 'building/1'}, 'measurements': {'private': {}}}
        for mode in ('full', 'delta'):
            result = context_guide(LOCAL, mode=mode, flags=flags, metadata=metadata, regenerate=True)
            self.assertEqual(result['next']['op'], 'director')
            self.assertNotIn('private', str(result))
            self.assertNotIn('"minutes"', text(result))
            for token in ('--regenerate', 'null', 'replies', 'ticket', 'captured', 'rule_effects', 'invoke',
                          'arrivals', 'speech.Say', 'graph.events', 'verbatim', '违约', '遗忘', 'status_values'):
                self.assertIn(token, text(result))

    def test_domain_isolation_and_pending(self):
        runtime = dict(active='dream', facets={'dream': dict(actor='character:traveler', layer='sky')},
                       layers={'sky': FACET})
        other = dict(LOCAL, evolution=runtime)
        flags = {'director', 'author', 'speech'}
        result = context_guide(other, mode='full', flags=flags, metadata={'evolution': FACET})
        self.assertEqual(result, context_guide(REMOTE, mode='full', flags=set(), metadata={'evolution': FACET}))
        for output in (result, help_guide(other, 'give'), help_guide(other, 'topics')):
            self.assertIn('advance', text(output))
            for token in ('minutes', 'inventory', 'director', 'author', 'speech'):
                self.assertNotIn(token, str(output))
        pending = dict(FACET, pending=[CHOICE])
        for output in (context_guide(other, mode='delta', flags=flags, metadata={'evolution': pending}),
                       help_guide(dict(LOCAL, evolution=dict(runtime, pending={'dream': [CHOICE]})), 'move'),
                       preview_guide(dict(OK, evolution=pending))):
            self.assertEqual(output['next']['op'], 'stop')
            self.assertIn('pending[0]', text(output))
            self.assertNotIn('private', str(output))
            self.assertNotIn('advance', text(output))

    def test_give_and_variants(self):
        def full(state):
            return context_guide(state, mode='full', flags=set(), metadata={})

        self.assertIn('help give', text(full(LOCAL)))
        delta = context_guide(LOCAL, mode='delta', flags=set(), metadata={})
        self.assertEqual(delta['more'][0], 'give')
        self.assertIn('真交物', delta['decision'])
        self.assertNotIn('help give', text(full(REMOTE)))
        self.assertNotIn('help give', text(full(dict(LOCAL, characters={'traveler': dict(ACTOR, inventory=[])}))))
        plan = help_plan(LOCAL, 'give')
        normal = guide(plan)
        action = json.loads(normal['decision'].splitlines()[1])
        self.assertEqual(action['roles']['actor'], 'character:traveler')
        self.assertNotIn('private_book', str(normal))
        for variant in ('tutorial', 'normal', 'brief', 'reference'):
            changed = guide(replace(plan, variant=variant))
            self.assertEqual(normal['next'], changed['next'])
            self.assertIn('不等于在场', text(changed))
            self.assertIn('inventory.Give', text(changed))
        remote = help_guide(REMOTE, 'give')
        self.assertEqual(remote['topic'], 'interaction.give_unlocated')
        self.assertNotIn('inventory.Give', text(remote))
        self.assertEqual(remote['next']['op'], 'stop')

    def test_help_and_query_do_not_authorize(self):
        for topic, field in [('pay', 'payments'), ('move', 'routes')]:
            self.assertIn(field, json.loads(help_guide(LOCAL, topic)['decision'].splitlines()[1]))
            self.assertNotIn(field, text(help_guide(REMOTE, topic)))
            self.assertNotIn(topic, text(help_guide(REMOTE, 'topics')))
        self.assertEqual(help_guide(LOCAL, 'locate')['next']['op'], 'locate')
        self.assertNotIn('apply', text(help_guide(LOCAL, 'author')))
        self.assertIn('confirmed', help_guide(LOCAL, 'author-apply')['next']['requires'])
        self.assertNotIn('private', str(help_guide(LOCAL, '../private')))
        self.assertEqual(query_guide('graph')['next']['op'], 'stop')

    def test_action_review_uses_structured_results(self):
        empty = preview_guide(OK)
        self.assertIn('outcomes 为空', text(empty))
        self.assertIn('逐字核对 input', text(empty))
        self.assertNotIn('help give', text(preview_guide(dict(OK, evolution=FACET))))
        self.assertNotIn('help give', text(preview_guide(dict(OK, simulation=SIM), director=True)))
        give = preview_guide(dict(OK, outcomes=[{'type': 'inventory.Give'}]))
        self.assertIn('同一原物', text(give))
        self.assertIn(['data', 'outcomes', 0, 'type'], give['evidence'])
        self.assertNotIn('同一原物', text(preview_guide(dict(OK, outcomes=[{'id': 'inventory.Give'}]))))

    def test_complete_vs_probe(self):
        for result in (OK, dict(version=VERSION, stats={}, graph={}, outcomes=[])):
            self.assertEqual(preview_guide(result)['next']['op'], 'commit')
        probe = dict(version=VERSION, simulation=SIM)
        self.assertEqual(preview_guide(probe)['next']['op'], 'stop')
        self.assertEqual(preview_guide(probe, director=True)['next']['op'], 'preview')
        rejected = preview_guide(dict(OK, simulation=dict(SIM, director={'discarded': ['news']})))
        self.assertEqual(rejected['status'], 'revise')
        self.assertEqual(rejected['next']['op'], 'preview')
        requests = [{'task_id': 'one'}, {'task_id': 'two'}]
        result = preview_guide(dict(OK, simulation=dict(SIM, director={'requests': requests})), regenerate=True)
        self.assertEqual(result['status'], 'needs_input')
        self.assertIn('2 项', text(result))
        self.assertIn('--regenerate', text(result))
        self.assertIn('director_replies', text(result))

    def test_building_and_interrupt_priority(self):
        result = preview_guide(dict(OK, building=BUILDING, valid=False))
        self.assertEqual(result['evidence'][0], ['data', 'building', 'requests', 0])
        self.assertEqual(result['next'], dict(op='preview', requires=['review_sources', 'same_base']))
        self.assertNotIn('private', str(result))
        checked = preview_guide(dict(OK, building=dict(BUILDING, requests=[], ticket='a'*64)))
        self.assertEqual(checked['next']['op'], 'commit')
        self.assertIn('ticket', text(checked))
        sim = dict(SIM, status='interrupted', actual_end_time=2, director={'requests': [{'task_id': 'job'}]})
        settled = dict(sim, reason='电话响起。', director={})
        self.assertEqual(preview_guide(dict(OK, simulation=settled))['next'],
                         dict(op='commit', requires=['same_base', 'stop_at_interrupt']))
        for kwargs in (dict(director=True), dict()):
            for unsafe in (dict(sim, reason='电话响起。'), dict(settled, reason=None), dict(settled, director={'discarded': ['job']})):
                self.assertNotEqual(preview_guide(dict(OK, simulation=unsafe), **kwargs)['next']['op'], 'commit')
        stopped = preview_guide(dict(OK, simulation=sim, building=BUILDING))
        self.assertEqual(stopped['status'], 'revise')
        self.assertIn('2 分钟', stopped['decision'])
        self.assertIn('director_replies', text(stopped))
        self.assertIn('source_matches', text(stopped))
        domain = preview_guide(dict(OK, evolution=FACET, evolution_report=dict(interrupted=True, actual_until=8)))
        self.assertIn('时钟 8', text(domain))
        self.assertEqual(domain['next']['op'], 'preview')

    def test_fail_closed(self):
        for report in ({'valid': True}, dict(OK, version=''), dict(OK, unknown=True), dict(OK, outcomes=None),
                       dict(OK, simulation={}), dict(OK, simulation=dict(SIM, actual_end_time=9)),
                       dict(OK, evolution=dict(FACET, space='unknown')), dict(OK, building=dict(BUILDING, requests=[])),
                       dict(OK, building=dict(BUILDING, requests=[{'kind': 'unknown'}]))):
            self.assertEqual(preview_guide(report)['next']['op'], 'stop')
        plan = context_plan(LOCAL, mode='full', flags=set(), metadata={})
        req = request(plan)
        self.assertEqual(req['audience'], 'narrator')
        blocks = render(catalog(), req)['blocks']
        for invalid in (blocks[:-1], [blocks[1], *blocks[1:]]):
            with patch('meanwhile.apps.story.teaching.adapter.render', return_value={'blocks': invalid}):
                failed = guide(plan)
                self.assertEqual(failed['next']['op'], 'stop')
                self.assertEqual(failed['template']['id'], 'recovery.fallback')
                self.assertNotIn('"minutes"', text(failed))
