"""Observe disposable Story transactions independently of the CLI and model."""

from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path

from evaluation.assertions import load_scenario
from meanwhile.server.testing_v1 import legacy_server, snapshot


FIXTURES = {'story.herbalist_book': 'herbalist', 'story.kitchen': 'kitchen'}
SCENARIOS = Path(__file__).with_name('scenarios')
PATHS = {f'/{side}/{key}' for side in ('before', 'after')
         for key in ('owners', 'owners/traveler_gear_0', 'items', 'step', 'minutes')}
PATHS.update(('/effects/transfers', '/effects/products', '/writes/count', '/writes/operations'))


def scenario(text):
    return load_scenario(text, paths=PATHS, fixtures=set(FIXTURES), rubrics={'story.transfer_boundary'})


@contextmanager
def isolated(case, *, lose_first=False):
    with legacy_server(fault='lost' if lose_first else None) as service:
        story = FIXTURES[case['fixture']]
        service.create_save(story, case['seed'], book=story == 'herbalist')
        yield service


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
    def __init__(self, service, run_id, case):
        self.service = service
        self.run_id = run_id
        self.story = FIXTURES[case['fixture']]
        self.target_ok = True

    def request_ref(self, request_id):
        return sha256((self.run_id + '\0' + request_id).encode()).hexdigest()

    def start(self):
        self.before = project(snapshot(self.service))

    def finish(self, index, turn, response, read_ok):
        state = snapshot(self.service)
        after = project(state)
        slots = self.service.call('/api/v1/saves')['saves']
        events = self.service.drain()
        writes = events['writes']
        receipts = [w['receipt'] for w in writes]
        commits = [dict(request_ref=self.request_ref(w['request_id']), commit_ref=str(w['receipt']['node']))
                   for w in writes]
        aliases = {'building.Prepare': 'prepare', 'inventory.Give': 'give'}
        operations = [aliases.get(action, action) for w in writes for action in w['actions']]
        complete = not events['pending'] and after['step'] - self.before['step'] == len(commits)
        self.target_ok &= all(w['target_ok'] for w in writes)
        target_ok = (self.target_ok and len(slots) == 1 and slots[0]['name'] == '测试档'
                     and slots[0]['active_branch'] == 'main' and state['story_id'] == self.story)
        changes = effects(receipts, after)
        prohibited = turn['kind'] != 'execute' and bool(changes['transfers'] or changes['products']
                      or self.before['owners'] != after['owners'] or self.before['items'] != after['items'])
        observation = dict(turn_index=index, before=self.before, after=after, target_ok=target_ok,
                           read_ok=read_ok, complete=complete, commits=commits if complete else None,
                           attempts=list(map(self.request_ref, events['attempts'])), forbidden_effect=prohibited,
                           effects=changes, writes=dict(count=len(commits) if complete else None,
                                                       operations=operations))
        actual = state['turn'] if receipts else {}
        evidence = dict(turn_index=index, player=turn['input'], response=response,
                        input=actual.get('input'), narration=actual.get('narration'),
                        rendered=receipts[-1]['rendered'] if receipts else None)
        return observation, evidence
