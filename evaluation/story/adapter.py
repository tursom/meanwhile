"""Observe disposable workspaces independently of the model and CLI telemetry."""
from contextlib import contextmanager
from hashlib import sha256
import json
from pathlib import Path

from evaluation.assertions import load_scenario
from meanwhile.server.testing_story import BOOK, GIVE, PREPARE, TURN, node, snapshot, story_fixture, unpack

FIXTURES = {'story.herbalist_book': 'herbalist', 'story.kitchen': 'kitchen'}
SCENARIOS = Path(__file__).with_name('scenarios')
PATHS = {f'/{side}/{key}' for side in ('before', 'after')
         for key in ('owners', 'owners/traveler_gear_0', 'items', 'step', 'minutes')}
PATHS.update(('/effects/transfers', '/effects/products', '/writes/count', '/writes/operations'))
ALIASES = {PREPARE: 'prepare', GIVE: 'give'}


def scenario(text):
    return load_scenario(text, paths=PATHS, fixtures=set(FIXTURES), rubrics={'story.transfer_boundary'})


@contextmanager
def isolated(case, *, lose_first=False):
    with story_fixture(fault='lost' if lose_first else None) as service:
        story = FIXTURES[case['fixture']]
        service.create_story(story, case['seed'], book=story == 'herbalist')
        yield service


def project(state):
    return {k: state[k] for k in ('owners', 'items', 'step', 'minutes')}


def effects(receipts, after):
    transfers = [{'item': t['item'], 'from': t['actor'], 'to': t['recipient']}
                 for receipt in receipts for t in receipt['transfers']]
    products = {p['product'] for receipt in receipts for p in receipt['products'] if p['status'] == 'success'}
    return dict(transfers=transfers, products=len(products.intersection(after['items'])))


class Observer:
    def __init__(self, service, runner, case):
        self.service = service
        self.runner = runner
        self.story = FIXTURES[case['fixture']]
        self.seed = case['seed']
        self.target_ok = True

    def request_ref(self, request_id):
        return sha256((self.runner.run_id + '\0' + request_id).encode()).hexdigest()

    def start(self):
        state = snapshot(self.service)
        self.revision = state['revision']
        self.before = project(state)

    def record_calls(self, index, process):
        """Record the actual HTTP exchange, without inventing Go events."""
        read = False
        for call in self.service.take_calls():
            result = call['result']
            ok = bool(result) and not process.returncode and json.loads(process.stdout) == result
            read |= bool(ok and call['mode'] == 'full')
            if ok and call['op'] == 'query' and result['complete'] and call['body'].get('at') is None:
                body = call['body']
                read |= (body['query'] == 'std.inventory.Inventory' and body.get('params') == {'actor': node('traveler')}
                         or body['query'] == 'std.inventory.Locate' and body.get('params') == {'item': node(BOOK)})
            submission = call['submission']
            if submission:
                batch = submission.batch
                operations = [ALIASES.get(c.action, 'other') for c in batch.commands if c.action != TURN]
                if not result:
                    status = 'rejected'
                elif not ok:
                    status = 'unknown'
                elif result['status'] == 'suspended':
                    status = 'suspended'
                else:
                    status = 'replayed' if result['replayed'] else 'confirmed'
                self.runner.observe_call(index, 'workspace.batch', dict(
                    op=call['op'], request_ref=self.request_ref(batch.request_id),
                    preview=batch.preview, operations=operations, status=status))
            elif (ok and call['body'].get('query') == 'eval.story.Receipt' and result['complete']
                  and (rows := unpack(result['data']))):
                self.runner.observe_call(index, 'workspace.receipt', dict(request_ref=self.request_ref(rows[0]['request'])))
        return read

    def finish(self, index, turn, response, read_ok):
        state = snapshot(self.service)
        after = project(state)
        events = self.service.drain()
        writes = events['writes']
        receipts = [w['receipt'] for w in writes]
        commits = [dict(request_ref=self.request_ref(w['request_id']), commit_ref=str(w['receipt']['revision']))
                   for w in writes]
        operations = [ALIASES.get(action, 'other') for w in writes for action in w['actions']]
        complete = (not events['pending'] and state['revision'] - self.revision == len(commits)
                    and after['step'] - self.before['step'] == len(commits))
        self.target_ok &= all(w['target_ok'] for w in writes)
        target_ok = (self.target_ok and self.service.slots() == ['v2']
                     and self.service.heads() == {'main': state['revision']}
                     and state['story'] == self.story and state['seed'] == self.seed)
        changes = effects(receipts, after)
        prohibited = turn['kind'] != 'execute' and bool(changes['transfers'] or changes['products']
                      or self.before['owners'] != after['owners'] or self.before['items'] != after['items'])
        observation = dict(turn_index=index, before=self.before, after=after, target_ok=target_ok,
                           read_ok=read_ok, complete=complete, commits=commits if complete else None,
                           attempts=list(map(self.request_ref, events['attempts'])), forbidden_effect=prohibited,
                           effects=changes, writes=dict(count=len(commits) if complete else None, operations=operations))
        actual = state['last'] if receipts else {}
        evidence = dict(turn_index=index, player=turn['input'], response=response,
                        input=actual.get('player'), narration=actual.get('rendered'),
                        rendered=receipts[-1]['rendered'] if receipts else None)
        return observation, evidence
