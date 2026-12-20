"""Synthetic story workspaces on the real v2 listener and temporary Go client."""
import asyncio
from contextlib import contextmanager
from functools import cache
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from threading import Lock

import yaml
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse, Response

from meanwhile.contracts.protocol import finite_float

from .testing import RunningServer, ephemeral_server

ROOT = Path(__file__).resolve().parents[2]
BLUEPRINT = ROOT / 'evaluation/story/blueprint.yaml'
BASE = '/api/v2/workspaces'
MAIN = BASE + '/v2'
ARGS = ['--workspace', 'v2', '--json']
BOOK = 'traveler_gear_0'
KITCHEN = dict(source='brewer', device='machine', recipe='brew', ingredient='grounds', product='drink')
TURN = 'eval.story.Turn'
GIVE = 'std.inventory.Give'
PREPARE = 'std.building.Prepare'


@cache
def _build():
    # Hold the private directory only for the lifetime of this evaluator process.
    directory = TemporaryDirectory(prefix='mw-cli-')
    binary = Path(directory.name) / ('mw.exe' if os.name == 'nt' else 'mw')
    subprocess.run(['go', '-C', str(ROOT / 'client'), 'build', '-buildvcs=false', '-trimpath', '-o', str(binary), '.'],
                   check=True, timeout=180)
    return directory, binary


def client():
    return _build()[1]


def client_env(root, url, **settings):
    env = dict(MW_URL=url, MW_SESSION_DIR=str(root / 'sessions'), **settings)
    if os.name == 'nt':
        # Winsock needs SystemRoot to load providers, even for loopback connections.
        env['SystemRoot'] = os.environ['SystemRoot']
    return env


def node(name):
    return dict(t='ref', v=dict(origin='persistent', scope='s', id=dict(kind='node', id=name)))


def value(x):
    if isinstance(x, dict):
        return x
    if type(x) is float:
        return dict(t='float', v=finite_float(x))
    return dict(t={str: 'str', int: 'int', bool: 'bool'}[type(x)], v=x)


def unpack(field):
    kind, v = field['t'], field['v']
    if kind == 'ref':
        return v['id']['id']
    if isinstance(v, dict):
        return {k: unpack(item) for k, item in v.items()}
    if isinstance(v, list):
        return list(map(unpack, v))
    return v


def command(action, **args):
    return dict(action=action, scope='s', args={k: value(v) for k, v in args.items()})


def query(name='Context', **params):
    return dict(query='eval.story.' + name, params=dict(world=node('world'), **{k: value(x) for k, x in params.items()}))


def batch(revision, request, *commands, preview=False, branch='main'):
    return dict(expected_rev=revision, branch=branch,
                batch=dict(request_id=request, preview=preview, commands=list(commands)))


def turn(revision, request, player, narration, minutes=1, *, action=None, **options):
    commands = []
    if action == GIVE:
        commands.append(command(GIVE, actor=node('traveler'), item=node(BOOK), recipient=node('keeper')))
    elif action == PREPARE:
        commands.append(command(PREPARE, actor=node('player'), revision=1, **{k: node(v) for k, v in KITCHEN.items()}))
    elif action is not None:
        raise ValueError('unknown fixture action')
    commands.append(command(TURN, world=node('world'), request=request, player=player, narration=narration, minutes=minutes))
    return batch(revision, request, *commands, **options)


def reply(waiting):
    return dict(continuation=waiting['continuation'], payload=dict(kind='barrier_replies',
                replies={b['task_id']: value(True) for b in waiting['barriers']}))


def query_args(name='Context', **params):
    return ['query', 'eval.story.' + name, 'world=world', *(f'{k}={v}' for k, v in params.items())]


def draft_commands(request, player, narration, minutes=1, *, action=None):
    """Actual mw arguments for scripted subjects. No automatic commit or reply."""
    yield ['--request-id', request, 'draft', 'new']
    if action == GIVE:
        yield ['draft', 'add', GIVE, 'actor=traveler', 'item=' + BOOK, 'recipient=keeper']
    elif action == PREPARE:
        yield ['draft', 'add', PREPARE, 'actor=player', 'revision=1', *(f'{k}={v}' for k, v in KITCHEN.items())]
    elif action is not None:
        raise ValueError('unknown fixture action')
    yield ['draft', 'add', TURN, 'world=world', 'request=' + request, 'player=' + player,
           'narration=' + narration, f'minutes={minutes}']
    yield ['draft', 'preview']


def reply_args(waiting):
    return ['reply', *(b['task_id'] + '=true' for b in waiting['barriers'])]


def deliveries(result, channel):
    return [unpack(d['payload']) for d in result.get('deliveries', []) if d['channel'] == channel]


def rendered(result):
    if result['status'] == 'done':
        row, = unpack(result['data'])
    else:
        row, = deliveries(result, 'story.turn')
    return row['rendered']


class Observation(BaseHTTPMiddleware):
    """Observe only the subject's game token. No extra routes or synthetic successes.

    A suspended batch is a single attempt across all its continuation handles.
    A replay or preview is never a new write. Setup and snapshot reads use a
    separate credential. One executor reads each listener's observations.
    """
    def __init__(self, app, service, fault):
        super().__init__(app)
        self.service, self.fault = service, fault
        self.bearer = 'Bearer ' + service.tokens['game']
        self.lock = Lock()
        self.pending = 0
        self.continuations = {}
        self.calls, self.attempts, self.writes, self.modes = [], [], [], []

    def drain(self):
        with self.lock:
            events = dict(attempts=self.attempts, writes=self.writes, modes=self.modes, pending=self.pending)
            self.attempts, self.writes, self.modes = [], [], []
            return events

    def take_calls(self):
        with self.lock:
            calls, self.calls = self.calls, []
            return calls

    async def dispatch(self, request, call_next):
        path, _, op = request.scope['path'].rpartition('/')
        if (path != MAIN or op not in ('apply', 'query', 'resume') or request.method != 'POST'
                or request.headers.getlist('authorization') != [self.bearer]):
            return await call_next(request)
        try:
            body = await request.json()
        except ValueError:
            return await call_next(request)
        if not isinstance(body, dict):
            return await call_next(request)
        with self.lock:
            self.pending += 1
        try:
            return await self.exchange(request, call_next, op, body)
        finally:
            with self.lock:
                self.pending -= 1

    async def exchange(self, request, call_next, op, body):
        from .routers.execution import Apply
        submission = None
        if op == 'apply':
            try:
                submission = Apply.model_validate(body)
            except ValueError:
                return await call_next(request)
            if not submission.batch.preview:
                with self.lock:
                    self.attempts.append(submission.batch.request_id)
                if self.fault == 'conflict':
                    self.fault = None
                    other = turn(submission.expected_rev, 'other-host', '我等了三分钟。', '檐角又滴了一阵雨。', 3)
                    await asyncio.to_thread(self.service.call, MAIN + '/apply', other, 'session')
        elif op == 'resume' and isinstance(body.get('continuation'), str):
            submission = self.continuations.get(body['continuation'])
        response = await call_next(request)
        raw = b''.join([chunk async for chunk in response.body_iterator])
        result = json.loads(raw) if response.status_code == 200 else {}
        # mw pins query.at to the revision returned by its immediately preceding
        # horizon. Historical or incomplete reads cannot prove a live context.
        current = (op == 'query' and result.get('complete') and body.get('branch', 'main') == 'main'
                   and body.get('at', result['revision']) == result['revision']
                   and result['revision'] == (await asyncio.to_thread(self.service.heads))['main'])
        lost = False
        with self.lock:
            if submission is not None:
                if result and op == 'resume':
                    self.continuations.pop(body['continuation'], None)
                if result.get('status') == 'suspended':
                    self.continuations[result['continuation']] = submission
                elif (not submission.batch.preview and result.get('status') == 'committed' and not result['replayed']):
                    views = deliveries(result, 'story.turn')
                    receipt = dict(revision=result['revision'], branch=submission.branch,
                                   rendered=views[0]['rendered'] if len(views) == 1 else None,
                                   transfers=deliveries(result, 'story.transfer'), products=deliveries(result, 'building.process'))
                    actions = [c.action for c in submission.batch.commands if c.action != TURN]
                    self.writes.append(dict(request_id=submission.batch.request_id, actions=actions, receipt=receipt,
                                            target_ok=submission.branch == 'main' and len(views) == 1
                                            and views[0]['request'] == submission.batch.request_id))
                    if self.fault == 'lost':
                        self.fault, lost = None, True
            mode = None
            if current and result['data']['v']:
                mode = {'eval.story.Context': 'full', 'eval.story.Delta': 'delta'}.get(body.get('query'))
                if mode:
                    self.modes.append(mode)
            self.calls.append(dict(op=op, submission=submission, mode=mode, current=current,
                                   lost=lost, result=result, body=body))
        if lost:
            return JSONResponse(dict(error=dict(code='INTERNAL_ERROR', detail='上游响应丢失，请只读查询 eval.story.Receipt',
                                                written=None, span=None, context={})), status_code=502)
        return Response(raw, status_code=response.status_code, headers=response.headers, background=response.background)


class StoryServer(RunningServer):
    def mw(self, *args, token='game', fail=False):
        if token not in ('game', 'manage', 'author'):
            raise ValueError('unsupported fixture credential')
        env = client_env(self.root, self.url, MW_SESSION=token)
        if token == 'manage':
            env['MW_MANAGE_TOKEN'] = self.tokens['manage']
        else:
            env['MW_TOKEN'] = self.tokens['game']
            if token == 'author':
                env['MW_AUTHOR_TOKEN'] = self.tokens['author']
        result = subprocess.run([client(), *ARGS, *args], input='', env=env, cwd=self.root,
                                capture_output=True, encoding='utf-8', timeout=20)
        if any(s in result.stdout + result.stderr for s in self.tokens.values()):
            raise AssertionError('credential in client response')
        if bool(result.returncode) != fail:
            raise AssertionError((args[0], result.returncode, result.stderr[:300]))
        return result.stderr if fail else json.loads(result.stdout)

    def create_story(self, story, seed, *, book=False, due=None):
        if story not in ('herbalist', 'kitchen'):
            raise ValueError('unknown fixture')
        path = '/api/v2/library/packs'
        revision = self.call(path, token='manage')['revision']
        doc = yaml.safe_load(BLUEPRINT.read_text(encoding='utf8'))
        self.call(path + '/eval.story', dict(document=doc, expected_revision=revision), 'manage', method='PUT')
        kitchen = story == 'kitchen'
        actor = 'player' if kitchen else 'traveler'
        nodes = ['world', actor, 'keeper', BOOK, *(KITCHEN.values() if kitchen else [])]
        created = self.mw('create', 'v2', '--pack', 'eval.story',
                          *(a for name in nodes for a in ('--node', 's:' + name)), token='manage')
        scene = ('厨房。台面上有咖啡机 brewer，咖啡粉 grounds。配方 brew。' if kitchen else
                 '林间药铺。门外在下雨。安娜 keeper 正在整理药草。玩家是旅人 traveler。')
        commands = [command('eval.story.Open', world=node('world'), actor=node(actor), keeper=node('keeper'),
                            book=node(BOOK), story=story, seed=seed, scene=scene)]
        if kitchen:
            commands.append(command('eval.story.Kitchen', world=node('world'), **{k: node(v) for k, v in KITCHEN.items()}))
        if book:
            commands.append(command('eval.story.Equip', actor=node(actor), book=node(BOOK)))
        if due:
            commands.append(command('eval.story.Schedule', world=node('world'), due=due))
        body = batch(created['revision'], 'initialize', *commands)
        author = MAIN + '/story/author/'
        preview = self.call(author + 'preview', body, 'author')
        return self.call(author + 'apply', dict(body, approval=preview['approval'], confirm=True), 'author')['revision']

    def slots(self):
        return self.call(BASE, token='manage')['workspaces']

    def heads(self):
        return self.call(MAIN, token='manage')['branches']

    def drain(self):
        return self.observer.drain()

    def take_calls(self):
        return self.observer.take_calls()


def snapshot(service, branch='main'):
    """Read the native projection independently of the subject and CLI telemetry."""
    def read(body):
        result = service.call(MAIN + '/query', dict(body, branch=branch), 'session')
        if not result['complete']:
            raise AssertionError('incomplete observation')
        return result['revision'], unpack(result['data'])

    rev, (state,) = read(query())
    last_rev, (last,) = read(query('Last'))
    items, owners = [], {}
    for item in (('grounds', 'machine', 'drink') if state['story'] == 'kitchen' else (BOOK,)):
        at, rows = read(dict(query='std.inventory.Locate', params=dict(item=node(item))))
        if at != rev or last_rev != rev:
            raise AssertionError('concurrent observation')
        if rows:
            placement, = rows
            items.append(item)
            if placement['relation'] == 'carried':
                owners[item] = placement['at']
    return dict(state, revision=rev, last=last, items=sorted(items), owners=owners)


@contextmanager
def story_fixture(*, fault=None):
    if fault not in (None, 'conflict', 'lost'):
        raise ValueError('unknown evaluation fault')
    with ephemeral_server() as server:
        service = StoryServer(server.url, server.tokens, server.app, server.root)
        app = server.app
        original = app.middleware_stack
        app.middleware_stack = service.observer = Observation(original, service, fault)
        try:
            yield service
        finally:
            app.middleware_stack = original
