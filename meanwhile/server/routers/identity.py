import asyncio

from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse

from meanwhile.server.accounts import Issue, Login, Revoke
from meanwhile.server.host import tenant, write
from meanwhile.server.policy import accept_tokens, policy


def register(app: FastAPI):
    accounts = app.state.accounts

    @app.post('/api/v2/auth/login')
    @policy(scope='public')
    def login(request: Request, body: Login):
        local = (request.client and request.client.host in ('127.0.0.1', '::1')
                 and request.url.hostname in ('localhost', '127.0.0.1', '::1')
                 and request.headers.get('origin') in (None, str(request.base_url).rstrip('/')))
        p = accounts.verify(body, local=local)
        return write(request, body, lambda: accounts.change(p, None), principal=p)

    @app.post('/api/v2/auth/logout')
    @policy(scope='session')
    def logout(request: Request):
        return write(request, None, lambda: accounts.change(request.state.principal, None))

    @app.get('/api/v2/me')
    @policy(scope='session')
    @accept_tokens('game', 'manage', 'author', 'collab')
    def me(request: Request):
        p = request.state.principal
        return {'principal': p.user_id, 'scope': p.kind, 'auth_epoch': p.epoch,
                'revision': accounts.read(p.user_id)['revision'], 'mode': accounts.mode,
                'features': sorted(app.state.features)}

    @app.get('/api/v2/me/tokens')
    @policy(scope='session')
    def tokens(request: Request):
        return accounts.list(request.state.principal)

    @app.post('/api/v2/me/tokens')
    @policy(scope='session', change_topic='account.tokens')
    def issue(request: Request, body: Issue):
        return write(request, body, lambda: accounts.change(request.state.principal, body))

    @app.delete('/api/v2/me/tokens')
    @policy(scope='session', change_topic='account.tokens')
    def revoke(request: Request, body: Revoke):
        return write(request, body, lambda: accounts.change(request.state.principal, body))

    @app.get('/api/v2/events', response_class=StreamingResponse)
    @policy(scope='session')
    @accept_tokens('game', 'manage', 'author', 'collab')
    async def events(request: Request):
        p = request.state.principal
        bus = tenant(request).events

        async def stream():
            with bus.subscribe() as queue:
                yield ': ready\n\n'
                while True:
                    try:
                        event = await asyncio.wait_for(queue.get(), 10)
                    except TimeoutError:
                        event = ''
                    if event is None or not accounts.current(p, p.user_id, p.epoch):
                        return
                    yield f'data: {event}\n\n' if event else ': keepalive\n\n'
        return StreamingResponse(stream(), media_type='text/event-stream', headers={'Cache-Control': 'no-cache'})
