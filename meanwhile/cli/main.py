"""Local server launcher and offline JSON host."""
import argparse
from importlib import metadata
import json
from pathlib import Path
import sys

import meanwhile_v2
import msgpack
import portalocker
from pydantic import ValidationError

from meanwhile.apps.collab import ChangeService, ImpactQueryService, ReviewService
from meanwhile.apps.core import MeanwhileError, Scheduler, WorkspaceUnitOfWork
from meanwhile.apps.core.blueprints import offline_blueprint
from meanwhile.apps.core.local import (
    DEFAULT_BACKEND, Create, Delete, DiskQuota, LocalWorkspaces, Name, NamedPosition, Position, RestorePosition,
    folder, read_packs, usage,
)
from meanwhile.apps.core.native import NativeEngine
from meanwhile.apps.core.workspace import canonical
from meanwhile.apps.story import AuthorService, CastingService, PlayService
from meanwhile.contracts import ApplyRequest, ErrorCode, QueryRequest, ResumeRequest
from meanwhile.contracts.protocol import DTO, U64, Timeline
from meanwhile.resources import packs_dir


BLUEPRINT_OPS = ('blueprints', 'blueprint-updates', 'blueprint-history',
                 'blueprint-resolve', 'blueprint-preview', 'blueprint-apply')


class StudioRequest(DTO):
    branch: Name = 'main'
    at: U64 | None = None


class LocalEvents:
    def publish(self, **event):
        print(json.dumps(event), file=sys.stderr)


def execute(root: Path, packs: Path, op: str, key: str, body: dict, quota: int, *, follow=False,
            backend=DEFAULT_BACKEND) -> dict:
    owner = 'local'
    host = LocalWorkspaces(folder(root, owner), NativeEngine(meanwhile_v2, msgpack), read_packs(packs),
                           quota=lambda: quota, backend=backend)
    service = host.workspaces
    play = PlayService(service)
    unit = WorkspaceUnitOfWork(Scheduler(), DiskQuota(root, quota, lambda p, e: (p, e) == (owner, 1),
                                                     portalocker.Lock), LocalEvents())
    if op == 'list':
        return {'workspaces': host.list()}
    if op == 'packs':
        return host.library().catalog()
    if not key:
        raise MeanwhileError(ErrorCode.SCHEMA_INVALID, 'workspace id required')
    if op == 'show':
        return host.describe(key)
    if op == 'studio':
        snapshot = StudioRequest.model_validate(body)
        return host.studio_at(key, snapshot.branch, snapshot.at).model_dump(by_alias=True)
    if op in BLUEPRINT_OPS:
        return offline_blueprint(host, unit, op, key, body)
    if op == 'timeline':
        host.open(key)
        return service.manage(key, Timeline(cmd='timeline', **{'branch': 'main', 'limit': 20, **body}))

    perms = ['read']
    if op not in ('query', 'context', 'impact', 'search', 'form'):
        perms.append('write')
    if op in ('author-preview', 'author-apply'):
        perms.append('author')
    if op == 'review':
        perms.append('approve')

    def dispatch():
        if op == 'create':
            return host.create(Create(id=key, **body))
        if op in ('branches', 'fork', 'tag', 'undo', 'delete', 'copy', 'archive', 'restore'):
            schema = {'delete': Delete, 'undo': Position, 'restore': RestorePosition}.get(op, NamedPosition)
            return host.mutate(key, op, schema.model_validate(body))
        write = 'write' in perms
        token = host.authority(key, owner, 1, perms, write=write)
        if op == 'resume':
            return service.resume(key, ResumeRequest(token=token, **body))
        expected_lock = body.get('expected_lock_id')
        payload = {name: value for name, value in body.items() if name != 'expected_lock_id'}
        if not write:
            req = QueryRequest(token=token, **payload)
            if req.overlays or expected_lock is not None:
                req.at = host.check_layout(key, req.branch, req.at, expected_lock)
            if op in ('impact', 'search'):
                return ImpactQueryService(service).execute(key, req)
            if op == 'form':
                return CastingService(service).form(key, req)
            return play.context(key, req)
        if op in ('author-preview', 'author-apply'):
            with host.isolated(key) as isolated:
                author = AuthorService(isolated, host.approval_key(key))
                if op == 'author-apply':
                    if payload.pop('confirm', False) is not True:
                        raise MeanwhileError(ErrorCode.UNAUTHORIZED, 'confirmation required')
                    approval = payload.pop('approval')
                req = ApplyRequest(token=token, **payload)
                if req.batch.overlays or expected_lock is not None:
                    host.check_layout(key, req.branch, req.expected_rev, expected_lock)
                if op == 'author-preview':
                    return author.preview(key, req)
                return author.apply(key, req, approval)
        req = ApplyRequest(token=token, **payload)
        if req.batch.overlays or expected_lock is not None:
            host.check_layout(key, req.branch, req.expected_rev, expected_lock)
        if op == 'casting-preview':
            return CastingService(service).preview(key, req)
        if op == 'change':
            return ChangeService(service).submit(key, req)
        if op == 'review':
            return ReviewService(service).submit(key, req)
        return play.verify(key, req) if op == 'verify' else play.turn(key, req)

    branch = body.get('branch', 'main')
    preview = op in ('verify', 'author-preview', 'casting-preview') or (
        op in ('apply', 'turn', 'change', 'review') and isinstance(body.get('batch'), dict)
        and body['batch'].get('preview'))
    topic = {'create': 'workspace.created', 'copy': 'workspace.created', 'restore': 'workspace.created',
             'review': 'collab.reviews', 'change': 'collab.changes'}.get(op, 'workspace.commit')
    while True:
        if 'write' not in perms or preview:
            result = dispatch()
        else:
            estimate = 0 if op == 'delete' else 65536 + len(canonical(body))
            if op == 'create':
                estimate += len(canonical(host.library().resolve(Create(id=key, **body).packs)))
            if op in ('archive', 'copy', 'restore'):
                estimate += usage(host.path(key)) * (1 if op == 'archive' else 2)
            result = unit.run(principal=owner, epoch=1, workspace_id=key, branch=branch,
                              topic=topic, bytes_needed=estimate,
                              archive=op == 'archive', commit=dispatch)
        if not follow or 'continuation' not in result:
            return result
        # Continuations belong to the live handle. Release the reservation and
        # wait for a single JSON reply payload without exiting this process.
        print(json.dumps(result, ensure_ascii=False), flush=True)
        body = {'continuation': result['continuation'], 'payload': json.loads(sys.stdin.readline())}
        op = 'resume'


def _version() -> str:
    try:
        return metadata.version('meanwhile-server')
    except metadata.PackageNotFoundError:
        # A checkout can be run directly without installing the distribution.
        import tomllib
        project = Path(__file__).resolve().parents[2] / 'pyproject.toml'
        if project.is_file():
            return tomllib.loads(project.read_text(encoding='utf8'))['project']['version']
        return 'unknown'


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else list(argv)
    # Keep the offline positional arguments and options in their original order.
    if argv[:1] == ['serve']:
        from .serve import main as serve
        return serve(argv[1:])

    parser = argparse.ArgumentParser(
        prog='meanwhile', usage='%(prog)s serve [options]\n       %(prog)s [options] op [workspace] [json]',
        description='Run "meanwhile serve" for the password-protected local Studio and API '
                    '(see "meanwhile serve --help"). The operations below run offline.')
    parser.add_argument('--version', action='version', version=f'meanwhile-server {_version()}')
    parser.add_argument('--root', type=Path, default=Path.home() / '.meanwhile',
                        help='private offline data directory, separate from the server (default: ~/.meanwhile)')
    parser.add_argument('--packs', type=Path, help='use this directory instead of the built-in blueprints')
    parser.add_argument('--quota', type=int, default=1 << 30)
    parser.add_argument('--backend', choices=('blobdb', 'sqlite'), default=DEFAULT_BACKEND,
                        help='store for new, copied and restored workspaces (default: %(default)s)')
    parser.add_argument('--follow', action='store_true', help='resume from one JSON payload per stdin line')
    parser.add_argument('op', choices='list packs show studio timeline create branches fork tag undo delete '
                        'copy archive restore apply turn query context verify resume form casting-preview '
                        'author-preview author-apply change review impact search'.split() + list(BLUEPRINT_OPS))
    parser.add_argument('workspace', nargs='?', default='')
    parser.add_argument('json', nargs='?', default='{}', help='request object or - for stdin '
                        '(required for blueprint-preview and blueprint-apply)')
    args = parser.parse_args(argv)
    try:
        if args.op in ('blueprint-preview', 'blueprint-apply') and args.json != '-':
            raise MeanwhileError(ErrorCode.SCHEMA_INVALID, 'use - to read blueprint credentials from stdin')
        body = json.loads((sys.stdin.readline() if args.follow and args.op not in BLUEPRINT_OPS else sys.stdin.read())
                          if args.json == '-' else args.json)
        if not isinstance(body, dict) or 'token' in body:
            raise ValueError('expected a request without credentials')
        print(json.dumps(execute(args.root, args.packs or packs_dir(), args.op, args.workspace, body, args.quota,
                                 follow=args.follow, backend=args.backend),
                         ensure_ascii=False))
        return 0
    except MeanwhileError as exc:
        error = exc
    except (ValidationError, ValueError, KeyError, TypeError) as exc:
        # Pydantic's default messages can include the complete signed request.
        detail = 'invalid blueprint request' if args.op in BLUEPRINT_OPS else str(exc)
        error = MeanwhileError(ErrorCode.SCHEMA_INVALID, detail)
    print(json.dumps(error.envelope(), ensure_ascii=False), file=sys.stderr)
    return 1
