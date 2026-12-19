"""Common real-service harness for the shipped GM desks."""
from uuid import uuid4

from meanwhile.apps.core.native import unpack_value

ROOT = '/api/v2/workspaces'


def ref(name, kind='node'):
    return dict(t='ref', v=dict(origin='persistent', scope='main', id=dict(kind=kind, id=name)))


def values(args):
    tags = {str: 'str', bool: 'bool', int: 'int'}
    return {k: v if isinstance(v, dict) else dict(t=tags[type(v)], v=v) for k, v in args.items()}


class Desk:
    def __init__(self, server, name, *nodes):
        self.server = server
        self.url = f'{ROOT}/{name}'
        self.pack = f'story.{name}'
        self.rev = server.call(ROOT, dict(id=name, packs=[self.pack], initial_nodes={'main': nodes}),
                               'manage')['revision']
        setup = server.call(self.url + '/studio-config', token='manage')
        assert not setup['warnings'] and [c['id'] for c in setup['configs']] == [self.pack]
        config, = setup['configs']
        schema = server.call(self.url + '/studio', token='manage')
        for action in config['actions'].values():
            assert action.get('defaults', {}).keys() <= schema['ops']['actions'][action['op']]['params'].keys()
        for module in config['modules'].values():
            if module.get('kind') == 'world_graph':
                continue
            source = module['source']
            assert source['params'].keys() == schema['views'][source['op']].keys()

    def operation(self, op):
        return op if '.' in op else f'{self.pack}.{op}'

    def act(self, op, *, author=False, reject=False, **args):
        cmd = dict(action=self.operation(op), scope='main', args=values(args))
        body = dict(expected_rev=self.rev, batch=dict(request_id=uuid4().hex, commands=[cmd]))
        if author:
            path = self.url + '/story/author/'
            preview = self.server.call(path + 'preview', body, 'author')
            result = self.server.call(path + 'apply', dict(body, approval=preview['approval'], confirm=True), 'author')
        elif reject:
            err = self.server.call(self.url + '/apply', body, expected=422)['error']
            assert err['code'] == 'GUARD_REJECTED' and err['written'] is False
            return
        else:
            result = self.server.call(self.url + '/apply', body)
        self.rev += 1
        assert result['status'] == 'committed' and result['revision'] == self.rev
        return [unpack_value(d['payload']) for d in result.get('deliveries', [])]

    def read(self, view, **args):
        result = self.server.call(self.url + '/query', dict(query=self.operation(view), params=values(args)))
        assert result['complete'] and result['revision'] == self.rev
        return unpack_value(result['data'])

    def move(self, actor, via, to, **options):
        self.act('std.spatial.Move', actor=actor, via=ref(via, 'edge'), destination=ref(to), **options)
