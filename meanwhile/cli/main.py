"""Offline JSON host. Use a private local root, separate from server deployments."""
import argparse
import json
from pathlib import Path
import sys

import meanwhile_v2
import msgpack
import portalocker
from pydantic import ValidationError

from meanwhile.apps.core import MeanwhileError, Scheduler, WorkspaceUnitOfWork
from meanwhile.apps.core.local import (
    Create, DiskQuota, LocalWorkspaces, NamedPosition, Position, RestorePosition,
    folder, read_packs, usage,
)
from meanwhile.apps.core.native import NativeEngine
from meanwhile.apps.core.workspace import canonical
from meanwhile.apps.story import PlayService
from meanwhile.contracts import ApplyRequest, ErrorCode, QueryRequest, ResumeRequest
from meanwhile.contracts.protocol import Timeline


class LocalEvents:
    def publish(self, **event):
        print(json.dumps(event), file=sys.stderr)


def execute(root: Path, packs: Path, op: str, key: str, body: dict, quota: int, *, follow=False) -> dict:
    owner = 'local'
    host = LocalWorkspaces(folder(root, owner), NativeEngine(meanwhile_v2, msgpack), read_packs(packs))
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
        return host.studio.schema(host.open(key)['docs']).model_dump(by_alias=True)
    if op == 'timeline':
        host.open(key)
        return service.manage(key, Timeline(cmd='timeline', **{'branch': 'main', 'limit': 20, **body}))

    def dispatch():
        if op == 'create':
            return host.create(Create(id=key, **body))
        if op in ('branches', 'fork', 'tag', 'undo', 'delete', 'copy', 'archive', 'restore'):
            schema = {'delete': Position, 'undo': Position, 'restore': RestorePosition}.get(op, NamedPosition)
            return host.mutate(key, op, schema.model_validate(body))
        write = op not in ('query', 'context')
        if op == 'resume':
            write = body['payload']['kind'] == 'barrier_replies'
        token = host.authority(key, owner, 1, ['read', 'write', 'approve'], write=write)
        if op == 'resume':
            return service.resume(key, ResumeRequest(token=token, **body))
        if not write:
            return play.context(key, QueryRequest(token=token, **body))
        req = ApplyRequest(token=token, **body)
        return play.verify(key, req) if op == 'verify' else play.turn(key, req)

    branch = body.get('branch', 'main')
    preview = op == 'verify' or (op in ('apply', 'turn') and body.get('batch', {}).get('preview'))
    while True:
        if op in ('query', 'context', 'verify'):
            result = dispatch()
        else:
            estimate = 65536 + len(canonical(body))
            if op in ('archive', 'copy', 'restore'):
                estimate += usage(host.path(key))
            result = unit.run(principal=owner, epoch=1, workspace_id=key, branch=branch,
                              topic=None if preview else 'workspace.commit', bytes_needed=estimate,
                              archive=op == 'archive', commit=dispatch)
        if not follow or 'continuation' not in result:
            return result
        # Continuations belong to the live handle. Release the reservation and
        # wait for a single JSON reply payload without exiting this process.
        print(json.dumps(result, ensure_ascii=False), flush=True)
        body = {'continuation': result['continuation'], 'payload': json.loads(sys.stdin.readline())}
        op = 'resume'


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog='meanwhile')
    parser.add_argument('--root', type=Path, default=Path.home() / '.meanwhile')
    parser.add_argument('--packs', type=Path, default=Path('packs'))
    parser.add_argument('--quota', type=int, default=1 << 30)
    parser.add_argument('--follow', action='store_true', help='resume from one JSON payload per stdin line')
    parser.add_argument('op', choices='list packs show studio timeline create branches fork tag undo delete '
                        'copy archive restore apply turn query context verify resume'.split())
    parser.add_argument('workspace', nargs='?', default='')
    parser.add_argument('json', nargs='?', default='{}', help='request object or - for stdin')
    args = parser.parse_args(argv)
    try:
        body = json.loads((sys.stdin.readline() if args.follow else sys.stdin.read())
                          if args.json == '-' else args.json)
        if not isinstance(body, dict) or 'token' in body:
            raise ValueError('expected a request without credentials')
        print(json.dumps(execute(args.root, args.packs, args.op, args.workspace, body, args.quota,
                                 follow=args.follow),
                         ensure_ascii=False))
        return 0
    except MeanwhileError as exc:
        error = exc
    except (ValidationError, ValueError, KeyError, TypeError) as exc:
        error = MeanwhileError(ErrorCode.SCHEMA_INVALID, str(exc))
    print(json.dumps(error.envelope(), ensure_ascii=False), file=sys.stderr)
    return 1
