"""Observe disposable Story transactions independently of the CLI and model."""

from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch
from urllib.request import ProxyHandler, build_opener

from fastapi import HTTPException

from evaluation.assertions import load_scenario
from tools import guidance_blind as blind


FIXTURES = {'story.herbalist_book': 'herbalist', 'story.kitchen': 'kitchen'}
SCENARIOS = Path(__file__).with_name('scenarios')
PATHS = {f'/{side}/{key}' for side in ('before', 'after')
         for key in ('owners', 'owners/traveler_gear_0', 'items', 'step', 'minutes')}
PATHS.update(('/effects/transfers', '/effects/products', '/writes/count', '/writes/operations'))


def scenario(text):
    return load_scenario(text, paths=PATHS, fixtures=set(FIXTURES), rubrics={'story.transfer_boundary'})


@contextmanager
def isolated(case):
    # The fixture temporarily binds process globals; do not run two in one process.
    service = blind.IsolatedHTTP()
    try:
        service.setUp()
        service.enterContext(patch('story_server.test_http.urlopen', build_opener(ProxyHandler({})).open))
        story = FIXTURES[case['fixture']]
        answers = {'gear': ['蓝皮书']} if story == 'herbalist' else {}
        blind.bridge.create_new_save('测试档', story, seed=case['seed'], switch_to=True, answers=answers)
        yield service
    finally:
        service.doCleanups()


def project(state):
    owners = {}
    for key, person in state['characters'].items():
        for item in person.get('inventory', []):
            owners[item] = key if item not in owners else None
    return dict(owners=owners, items=sorted(state['items']), step=state['step'],
                minutes=state['world']['elapsed_minutes'])


def effects(receipts, after):
    transfers, products = [], set()
    for receipt in receipts:
        for outcome in receipt.get('outcomes', []):
            roles = outcome.get('roles', {})
            if outcome['type'] == 'inventory.Give':
                transfers.append({'item': roles['item'].removeprefix('item:'),
                                  'from': roles['actor'].removeprefix('character:'),
                                  'to': roles['recipient'].removeprefix('character:')})
            if outcome['type'] == 'building.Process' and 'product' in roles:
                products.add(roles['product'].removeprefix('item:'))
    return dict(transfers=transfers, products=len(products.intersection(after['items'])))


class Observer:
    def __init__(self, service, run_id, case, *, lose_first=False):
        self.service = service
        self.story = FIXTURES[case['fixture']]
        self.receipts = []
        self.commits = []
        self.operations = []
        self.attempts = []
        self.pending = 0
        self.target_ok = True
        original = blind.Gameplay.commit

        def observe(game, save, branch, version, turn, request_id, regenerate):
            ref = sha256((run_id + '\0' + request_id).encode()).hexdigest()
            self.attempts.append(ref)
            self.pending += 1
            try:
                result, replay = original(game, save, branch, version, turn, request_id, regenerate)
                if not replay:
                    self.target_ok &= (save, branch, regenerate) == ('测试档', 'main', None)
                    self.receipts.append(result)
                    self.commits.append(dict(request_ref=ref, commit_ref=str(result['node'])))
                    draft = turn['draft'] if turn.get('protocol') == 'building/1' else turn
                    aliases = {'building.Prepare': 'prepare', 'inventory.Give': 'give'}
                    self.operations.extend(aliases.get(a['type'], a['type']) for a in draft.get('actions', []))
                    if lose_first and len(self.receipts) == 1:
                        raise HTTPException(502, '合成故障：确认丢失')
                return result, replay
            finally:
                self.pending -= 1

        service.enterContext(patch.object(blind.Gameplay, 'commit', observe))

    def start(self):
        self.start_commit = len(self.receipts)
        self.start_attempt = len(self.attempts)
        self.start_op = len(self.operations)
        self.before = project(blind.snapshot(self.service))

    def finish(self, index, turn, response, read_ok):
        state = blind.snapshot(self.service)
        after = project(state)
        slots = self.service.call('/api/v1/saves')['saves']
        receipts = self.receipts[self.start_commit:]
        commits = self.commits[self.start_commit:]
        complete = not self.pending and after['step'] - self.before['step'] == len(commits)
        target_ok = (self.target_ok and len(slots) == 1 and slots[0]['name'] == '测试档'
                     and slots[0]['active_branch'] == 'main' and state['story_id'] == self.story)
        changes = effects(receipts, after)
        prohibited = turn['kind'] != 'execute' and bool(changes['transfers'] or changes['products']
                      or self.before['owners'] != after['owners'] or self.before['items'] != after['items'])
        observation = dict(turn_index=index, before=self.before, after=after, target_ok=target_ok,
                           read_ok=read_ok, complete=complete, commits=commits if complete else None,
                           attempts=self.attempts[self.start_attempt:], forbidden_effect=prohibited,
                           effects=changes, writes=dict(count=len(commits) if complete else None,
                                                       operations=self.operations[self.start_op:]))
        actual = state['turn'] if receipts else {}
        evidence = dict(turn_index=index, player=turn['input'], response=response,
                        input=actual.get('input'), narration=actual.get('narration'),
                        rendered=receipts[-1]['rendered'] if receipts else None)
        return observation, evidence
