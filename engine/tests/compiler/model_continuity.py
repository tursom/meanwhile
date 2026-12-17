"""R4-A2 lab. Synthetic worlds only. No provider access without explicit operator grants."""

import argparse
from collections import Counter
from contextlib import closing
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory, mkdtemp
from unittest.mock import patch
from uuid import UUID, uuid4

from compiler import canonical
from domains import communication
from native_db import NativeDB
from runtime import host, tasks
from runtime.cognition_scheduler import CognitionScheduler
from runtime.model_gateway import StatelessModelGateway, SubjectAdapter
from runtime.phenomenal import CausalFreezeCapture, SECTIONS
from runtime.subjective_patch import SubjectivePatchApplier, root
import state
from test_native_facts import say
from test_recall_pages import turn
import timeline


PRIOR = '昨天傍晚曾看到鲍勃在书房门口匆忙收起一个信封。'
GOAL = '必须尽快找回关系妹妹安危的那封信。'
DENIAL = '我没有见过那封信。'
QUESTION = '你相信我吗？'
FUTURE = '信在邮局。'
GRAPH = root('anna', 1) + 'graph'


def require(ok, label):
    if not ok:
        raise ValueError(label)


class LabCapture(CausalFreezeCapture):
    """Hold out the seed node from passive association only. Add the controlled acoustic stimulus."""

    @staticmethod
    def capture(req, snapshot, perceptions, *, pending):
        items = tuple(i for i in snapshot.items if i.node != 'n0' or i.minute != 598)
        heard = tuple(replace(p, facets=(('speech_rate', 'fast'),))
                      if p.minute == 599 and p.words == DENIAL else p for p in perceptions)
        return CausalFreezeCapture.capture(req, replace(snapshot, items=items), heard, pending=pending)


def lexical(text):
    counts = Counter(ord(c) % 512 for c in text if c.isalnum())
    return [counts[i] for i in range(512)]


def scheduler(db):
    api = SubjectivePatchApplier(db, grant=lambda who, gen: 'v1' if (who, gen) == ('anna', 1) else None,
                                 encode=lexical)
    api.capture = LabCapture(tasks.Deliveries(ttl=120))
    return CognitionScheduler(api, actions=communication.default_actions(include_inventory=False))


def bob(key, text):
    return dict(say(key, text), roles=dict(actor='character:bob', room='scene:street'))


def seed(path):
    with closing(NativeDB(path, 'rwc')) as db:
        facts = state.initial(seed=19, casting=dict(add=dict(bob=dict(card='residents.ali', scene='street'))))
        facts['characters']['bob']['extensions']['visual_mark'] = dict(
            facts['characters']['anna']['extensions']['visual_mark'], value='灰色围巾')
        timeline.start(db, facts, layered_recall=True)
        api = scheduler(db).api
        api.enable('main', 'anna')
        hidden = dict(events={'postal_truth': dict(summary='信在邮局，鲍勃确实没见过那封信。')})
        timeline.play(db, turn(bob('arrival', '你好。'), minutes=598, graph=hidden))
        envelope, box = api.open('main', 'anna')
        about = envelope['payload']['new_perceptions'][0]['about']
        api.submit('main', box.registry.token, dict(operations=dict(create=[
            dict(ref='$old', kind='subjective.Thought', content=PRIOR, cues=['信封', '鲍勃']),
            dict(ref='$goal', kind='subjective.Intention', content=GOAL)],
            connect=[{'from': '$old', 'to': about, 'relation': 'concerns'}])))


def head(db):
    return db.info()['branches']['main']['head']


def snapshot(db, node):
    record = db._call('read', node=node, section='record')
    graph = db._call('private_batch', node=node, keys=[GRAPH]).get(GRAPH)
    return dict(record=record, world=canonical.digest(db.read(node)),
                subjective=None if graph is None else canonical.digest(graph))


def history(db):
    rows, node = [], head(db)
    while node is not None:
        row = snapshot(db, node)
        rows.append(row)
        node = row['record']['parent']
    return rows[::-1]


def align(expected, actual, names):
    """Only input-reference slots may establish the bijection; query slots must already exist."""
    expected = deepcopy(expected)

    def rows(old, new):
        for a, b in zip(old, new, strict=True):
            for slot in ('ref', 'about'):
                if slot in a:
                    token, current = a[slot]['handle'], b[slot]['handle']
                    require(names.setdefault(token, current) == current, 'alias drift')
                    a[slot]['handle'] = current

    for key in SECTIONS:
        rows(expected['input_slice'][key], actual['input_slice'][key])
    for old, new in zip(expected['recall'], actual['recall'], strict=True):
        if old['query'] and 'handle' in old['query']:
            old['query']['handle'] = names[old['query']['handle']]
        rows(old['result']['rows'], new['result']['rows'])
    require(len(set(names.values())) == len(names) and expected == actual, 'protocol mismatch')


def rebind(output, names):
    if type(output) is list:
        return [rebind(item, names) for item in output]
    if type(output) is not dict:
        return output
    return {k: names.get(v, v) if type(v) is str and k in (
        'handle', 'grounded_in_perception', 'from', 'to', 'target', 'subjective_context')
        else rebind(v, names) for k, v in output.items()}


def reference_counts(value):
    counts = Counter()
    if type(value) is list:
        for item in value:
            counts.update(reference_counts(item))
    if type(value) is dict:
        for key, item in value.items():
            if key in ('target', 'from', 'to', 'grounded_in_perception', 'subjective_context'):
                if type(item) is str and not item.startswith('$'):
                    counts['bare'] += 1
                elif type(item) is dict and 'handle' in item:
                    counts['structured'] += 1
            counts.update(reference_counts(item))
    return counts


class Recorder:
    """Private lab tape: exact body, parsed public JSON decision or parse-failure marker. No credentials."""

    def __init__(self, provider, attest, tape, sandbox, *, mode, dump):
        self.tape = tape
        self.dump = dump
        self.forbidden = (sandbox.registry.token, sandbox.registry.snapshot_root, '@engine/', '@subjective/',
                          'character:', 'scene:', 'branch_root', 'scope', 'generation', 'lease_id', 'EpistemicBindingTable',
                          'postal_truth', 'anna', 'bob', 'tursom')
        self.gateway = StatelessModelGateway(provider, attest=attest, inspect_wire=self.inspect, isolation_mode=mode,
                                            smoke_report=self.transport,
                                            audit=self.audit, features=[('speech_rate', 'fast')],
                                            action_schema={'speech.Say': {'words': 'string'}})

    def inspect(self, raw):
        text = raw.decode()
        data = json.loads(json.loads(text)['messages'][1]['content'])
        require(not any(secret in text for secret in self.forbidden), 'private wire field')
        require('信在邮局' not in str(data['input_slice']) and all(
            '信在邮局' not in str(pair['result']) for pair in data['recall']), 'future evidence')
        self.tape.append(dict(body=text))

    def audit(self, digest):
        self.tape[-1]['digest'] = digest.sha256
        self.tape[-1]['isolation_unverified'] = digest.isolation_unverified

    def transport(self, **status):
        self.tape[-1].setdefault('transport', {}).update(status)
        if self.dump:
            display('传输状态', status)

    def _call(self, role, data, **options):
        if self.dump:
            if not self.tape:
                display('初始认知切片', data['input_slice'])
            elif 'correction' in data:
                display('纠错提示', data['correction'])
            elif data['recall']:
                display('沙箱回想返回', data['recall'][-1]['result'])
            display(f'Hop {len(self.tape) + 1} 剩余预算', data['remaining'])
        if 'correction' in data:
            last = self.tape[-1]
            last['repaired'] = 'malformed' if last['reply'] is None else 'schema_or_reference'
            last['reply'] = None  # Replay only the rejection, never the discarded draft.
        try:
            output = self.gateway._call(role, data, **options)
        except host.MalformedCompletion:
            self.tape[-1]['reply'] = None
            if self.dump:
                print('模型输出：格式错误，未打印未解析文本。')
            raise
        if any(k in output for k in ('reasoning', 'reasoning_content', 'think')):
            self.tape[-1]['reply'] = None
            raise host.MalformedCompletion('unexpected reasoning fields')
        self.tape[-1]['references'] = dict(reference_counts(output))
        self.tape[-1]['reply'] = deepcopy(output)
        if self.dump:
            display('模型公开输出', output)
        return output


class Replay:
    def __init__(self, tape):
        self.tape, self.index, self.names = tape, 0, {}

    def _call(self, role, data, **options):
        entry = self.tape[self.index]
        self.index += 1
        require(role == 'subject' and sha256(entry['body'].encode()).hexdigest() == entry['digest'], 'wire digest')
        align(json.loads(json.loads(entry['body'])['messages'][1]['content']), data, self.names)
        if entry['reply'] is None:
            raise host.MalformedCompletion('recorded format error')
        return rebind(entry['reply'], self.names)


def observe(tape):
    requests = [json.loads(json.loads(e['body'])['messages'][1]['content']) for e in tape]
    final = tape[-1]['reply']
    ops = final['graph_patch']['operations']
    created = ops.get('create', [])
    return dict(hops=len(tape), corrections=sum('correction' in r for r in requests),
                repairs=dict(Counter(e['repaired'] for e in tape if 'repaired' in e)),
                references=dict(sum((Counter(e.get('references', {})) for e in tape), Counter())),
                truncated=any(not p['result']['complete'] for p in requests[-1]['recall']),
                recall_requests=sum((e['reply'] or {}).get('kind') == 'recall' for e in tape),
                bytes_used=requests[0]['remaining']['bytes'] - requests[-1]['remaining']['bytes'],
                retrieved_prior=any(PRIOR in str(p['result']) for p in requests[-1]['recall']),
                created=dict(Counter(r['kind'] for r in created)), sizes=[len(r['content']) for r in created],
                grounded=sum('grounded_in_perception' in r for r in created), revised=len(ops.get('revise', [])),
                reinterpreted=sum(e['relation'] == 'reinterpreted_by' for e in ops.get('connect', [])),
                attempts=[a['operation'] for a in final['action_attempts']])


def probe(s, arm, prior):
    # A separate delivery cannot consume any of the model's recall calls or references.
    (_, envelope, sandbox), = s.dispatch(budget=1)
    try:
        data = envelope['payload']
        row = next(r for r in data['new_perceptions'] if r.get('words') == (DENIAL if arm == 'A' else QUESTION))
        if arm == 'A':
            require(row['facets'] == {'speech_rate': 'fast'} and GOAL in str(data) and PRIOR not in str(data),
                    'seed visibility')
            require(PRIOR in str(sandbox.query_recall(row['about'])), 'unreachable seed memory')
        else:
            require(FUTURE not in str(data) and FUTURE not in str(sandbox.query_recall({'cue': '信在邮局'})),
                    'future at barrier')
            graph = s.db._call('private_batch', node=head(s.db), keys=[GRAPH])[GRAPH]
            received = {sandbox.registry.bindings[item['ref']['handle']]: item['text']
                        for k in SECTIONS for item in data[k] if 'text' in item}
            for key, node in prior.items():
                require(graph['nodes'][key] == node and received.get(('node', key)) == node['content'],
                        'missing previous decision')
                if node['cues']:
                    # Separate direct test of the frozen index, not a model-generated query.
                    (_, _, probe_box), = s.dispatch(budget=1, retry=True)
                    try:
                        rows = probe_box.query_recall({'cue': node['cues'][0]})['rows']
                        require(any(probe_box.registry.bindings[r['ref']['handle']] == ('node', key)
                                    and r['text'] == node['content'] for r in rows), 'missing recall evidence')
                    finally:
                        s.cancel_invocation(probe_box)
    finally:
        s.cancel_invocation(sandbox)


def display(label, value):
    print(label + ':', json.dumps(value, ensure_ascii=False, indent=2), flush=True)


def run_pair(path, experiment, providers=None, *, dump=False):
    prior = {}
    for arm, minute, words in [('A', 599, DENIAL), ('B', 600, QUESTION)]:
        step = experiment[arm]
        with closing(NativeDB(path, 'rw')) as db:
            s = scheduler(db)
            # Preserve the control record's identity for exact root comparison, not the delivery lease.
            with patch('runtime.cognition_scheduler.uuid4', return_value=UUID(step['window'])):
                action = 'line_' + arm.lower()
                s.suspend(turn(bob(action, words)), through=action, responders=('anna',))
            require(s.status()['window']['at'] == minute, 'incorrect cut')
            if arm == 'B':
                s.enqueue(620, say('later', FUTURE))
        with closing(NativeDB(path, 'rw')) as db:
            s = scheduler(db)
            if experiment.get('isolation') == 'isolation_unverified':
                s.api.capture.max_output_tokens = 3072
                s.api.capture.timeout_ms = 60000
            probe(s, arm, prior)
            (_, _, sandbox), = s.dispatch(budget=1)
            tape = step['tape']
            if dump:
                print(f'\n[{minute // 60:02}:{minute % 60:02}] {arm} {experiment["isolation"]}', flush=True)
            if providers is None:
                gateway = Replay(tape)
            else:
                mode = 'unverified_smoke' if experiment['isolation'] == 'isolation_unverified' else 'attested_isolated'
                gateway = Recorder(*providers[arm], tape, sandbox, mode=mode, dump=dump)
            before = db.info()
            try:
                receipt = SubjectAdapter(gateway, repairs=2).respond(s, sandbox)
            except host.HostError:
                require(db.info() == before and s.status()['window']['status'] == 'suspended', 'uncertain publication')
                raise
            if providers is None:
                require(gateway.index == len(tape), 'unused recorded hops')
            require(receipt['node'] == head(db), 'wrong answer node')
            outcome = s.resume(step['window'])
            require(s.resume(step['window']) == outcome, 'non-idempotent resume')
            require(db.read(head(db), 'world', 'elapsed_minutes') == minute, 'inference advanced clock')
            graph = db._call('private_batch', node=head(db), keys=[GRAPH])[GRAPH]
            if arm == 'A':
                prior = {key: row for key, row in graph['nodes'].items()
                         if row['minute'] == minute and row['tier'] == 'vivid'}
            settled = dict(answer=receipt['node'], outcome=canonical.digest(outcome), state=snapshot(db, head(db)))
            if providers is None:
                require(step['settled'] == settled, 'settlement mismatch')
            else:
                step['settled'] = settled
            if dump:
                display('已接受的变更', dict(graph_patch=tape[-1]['reply']['graph_patch'],
                        actions=[dict(type=r['type'], params=r['params']) for r in outcome['outcomes']],
                        minute=minute, root=settled['state']['record']['root']))
            del gateway, sandbox, s
    return len(prior)


def replay(folder):
    experiment = canonical.loads((folder / 'protocol.json').read_bytes())
    with patch('runtime.host.HTTPSConnection', side_effect=AssertionError('network forbidden')) as transport:
        with closing(NativeDB(folder / 'online.sqlite', 'ro')) as db:
            require(history(db) == experiment['history'], 'history mismatch')
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / 'offline.sqlite'
            shutil.copyfile(folder / 'seed.sqlite', path)
            run_pair(path, experiment)
            with closing(NativeDB(path, 'ro')) as db:
                require(history(db) == experiment['history'], 'offline roots differ')
        transport.assert_not_called()


def experiment(folder, providers, *, smoke=False, dump=False):
    require(smoke or providers['A'][0].model != providers['B'][0].model, 'distinct model ids required')
    isolation = 'isolation_unverified' if smoke else 'attested_isolated'
    folder.mkdir(mode=0o700, exist_ok=False)
    seed(folder / 'seed.sqlite')
    path = folder / 'online.sqlite'
    shutil.copyfile(folder / 'seed.sqlite', path)
    record = {arm: dict(window=uuid4().hex, tape=[]) for arm in ('A', 'B')}
    record['isolation'] = isolation
    try:
        inherited = run_pair(path, record, providers, dump=dump)
    except host.HostError:
        summary = {arm: [dict(digest=e.get('digest'), repair=e.get('repaired'), transport=e.get('transport'),
                              references=e.get('references')) for e in record[arm]['tape']] for arm in ('A', 'B')}
        summary['isolation'] = isolation
        (folder / 'suspended.json').write_bytes(canonical.canonical_bytes(summary))
        raise
    with closing(NativeDB(path, 'ro')) as db:
        record['history'] = history(db)
    (folder / 'protocol.json').write_bytes(canonical.canonical_bytes(record))
    replay(folder)
    return dict(isolation=isolation, inherited_nodes=inherited,
                continuity=('reopen_only' if smoke else 'verified') if inherited else 'not_observed',
                observations={arm: observe(record[arm]['tape']) for arm in ('A', 'B')})


def deployment(arm):
    prefix = f'MEANWHILE_R4_{arm}_'

    def attest():
        caps = host.Capabilities(**json.loads(os.environ.get(prefix + 'CAPABILITIES', '{}')))
        require(caps.no_cross_task_cache and caps.no_shared_history, f'missing isolation grant for {arm}')
        return caps

    attest()
    provider = host.ChatProvider(os.environ[prefix + 'URL'], os.environ[prefix + 'MODEL'],
                                 os.environ.get(prefix + 'API_KEY', ''))
    return provider, attest


def endpoints(allow_shared):
    if allow_shared:
        url, key, model = (os.getenv('MEANWHILE_R4_SMOKE_' + name, '').strip()
                           for name in ('BASE_URL', 'API_KEY', 'MODEL'))
        if any((url, key, model)):
            require(url and key and model, 'incomplete smoke configuration')
            url = url.rstrip('/')
            if not url.endswith('/chat/completions'):
                url += '/chat/completions'
            return {arm: (host.ChatProvider(url, os.getenv(f'MEANWHILE_R4_{arm}_MODEL') or model, key), None)
                    for arm in ('A', 'B')}, True
    return {arm: deployment(arm) for arm in ('A', 'B')}, False


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=['online', 'replay'], nargs='?')
    parser.add_argument('folder', type=Path, nargs='?')
    parser.add_argument('--allow-shared-endpoint', action='store_true')
    parser.add_argument('--dump-transcript', action='store_true')
    args = parser.parse_args(argv)
    if args.allow_shared_endpoint and args.mode is None:
        args.mode = 'online'
    if args.mode is None or (args.mode == 'replay' and (not args.folder or args.allow_shared_endpoint)):
        parser.error('use online [folder] or replay folder')
    if args.mode == 'online':
        providers, smoke = endpoints(args.allow_shared_endpoint)
        folder = args.folder or Path(mkdtemp(prefix='meanwhile-r4-')) / 'trial'
        print('实验目录:', folder, flush=True)
        print(json.dumps(experiment(folder, providers, smoke=smoke, dump=args.dump_transcript), ensure_ascii=False))
    else:
        replay(args.folder)
        print('History and protocol verified offline.')


if __name__ == '__main__':
    main()
