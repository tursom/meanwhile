"""Offline v2 store format and index check with copy-only migration. Run from the repository root."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

import yaml

from meanwhile.apps.core.local import LocalWorkspaces, folder, read_packs
from meanwhile.apps.core.native import NativeEngine
from meanwhile.apps.core.workspace import MeanwhileError, canonical, digest
from tools.v2_workspace_check import inspect_workspace

HASH = re.compile('[0-9a-f]{64}')


def helper(name='v2-index-upgrade'):
    # Ask cargo for the artifact path, including custom target directories.
    built = subprocess.run(['cargo', 'build', '--locked', '--offline', '--manifest-path', 'native/v2/Cargo.toml',
                            '-p', 'meanwhile-py', '--bin', name, '--message-format=json-render-diagnostics'],
                           stdout=subprocess.PIPE, check=True)
    for line in built.stdout.splitlines():
        result = json.loads(line)
        if result.get('executable') and result['target']['name'] == name:
            return Path(result['executable'])
    raise ValueError('missing migration executable')


def load(path):
    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError(f'duplicate JSON field in {path.name}')
        return obj
    return json.loads(path.read_bytes(), object_pairs_hook=unique)


def fingerprint(root):
    files = {}
    pending = [root]
    while pending:
        for path in pending.pop().iterdir():
            name = path.relative_to(root).as_posix()
            if path.is_symlink() or not (path.is_dir() or path.is_file()):
                raise ValueError(f'unsupported file {name}')
            if path.is_dir():
                pending.append(path)
                files[name] = None
            else:
                if path.stat().st_nlink != 1 or path.name in {'store-wal', 'store-shm', 'store-journal'}:
                    raise ValueError(f'need a closed, standalone snapshot at {name}')
                with path.open('rb') as stream:
                    files[name] = hashlib.file_digest(stream, 'sha256').hexdigest()
    return digest(files)


def targets(root):
    # LocalWorkspaces accepts a single owner directory. The server and CLI
    # each have one additional level of hashed owner directories.
    owners = [root] if (root / 'workspaces').exists() or (root / 'library.json').exists() else sorted(root.iterdir())
    for owner in owners:
        if owner != root and (not HASH.fullmatch(owner.name) or not owner.is_dir()):
            raise ValueError(f'unrecognized owner directory {owner.name}')
        for item in owner.iterdir():
            if item.name not in {'library.json', 'workspaces', 'credentials.json', '.writer'}:
                raise ValueError(f'unrecognized owner entry {item.name}')
        if (owner / 'library.json').exists():
            yield owner / 'library.json'
        spaces = owner / 'workspaces'
        if spaces.exists():
            for path in sorted(spaces.iterdir()):
                yield path / 'manifest.json'


def verify_host(path, info, expected):
    import meanwhile_v2
    import msgpack
    engine = NativeEngine(meanwhile_v2, msgpack)
    docs = info['docs'] if path.name == 'manifest.json' else info
    if bytes(engine.compile_blueprint(docs)['pack_digest']).hex() != expected['target_digest']:
        raise ValueError('installed extension and migration compiler disagree')
    if path.name == 'manifest.json':
        host = LocalWorkspaces(path.parents[2], engine, [])
        try:
            if host.describe(info['id'])['branches'] != expected['history']['store']['branches']:
                raise ValueError('branch heads changed')
        finally:
            engine.close(info['id'])


def replacements(history):
    if history:
        for name, report in [('store', history['store']), *history['archives'].items()]:
            if report['legacy'] or report['format'] == 'config/2':
                yield name


def workspace_files(home, info):
    if (not isinstance(info['id'], str) or not info['id'] or folder(home.parent, info['id']) != home
            or not (home / 'approval.key').is_file() or (home / 'approval.key').stat().st_size != 32):
        raise ValueError('workspace path or instance key mismatch')
    if not isinstance(info['scopes'], list) or not info['scopes'] or not all(
            isinstance(scope, str) and scope for scope in info['scopes']):
        raise ValueError('invalid manifest scopes')
    if info.get('roots') is None and 'roots_origin' in info:
        raise ValueError('inconsistent genesis metadata')
    options = LocalWorkspaces.store_options(info)
    backend = LocalWorkspaces.store_uri(home, info).split(':', 1)[0]
    archives = sorted(p.name for p in home.iterdir() if HASH.fullmatch(p.name) and p.is_file())
    expected = {'store', 'approval.key', 'manifest.json', *archives}
    studio = home / 'studio.json'
    if not studio.is_symlink() and studio.is_file() and studio.stat().st_nlink == 1:
        expected.add('studio.json')  # Host metadata, copied with the workspace, never a world archive.
    if {p.name for p in home.iterdir()} != expected:
        raise ValueError('unexpected workspace files or missing store')
    return backend, options, archives


def inspect_target(binary, path, plan, target, publish, scratch):
    info = load(path)
    manifest = path.name == 'manifest.json'
    docs = info['docs'] if manifest else info
    key = digest(docs)
    target.update(plan_key=key, packages=[doc['pack']['id'] for doc in docs])
    job = {'docs': docs}
    if key in plan:
        if not isinstance(plan[key], dict):
            raise ValueError('repairs must be an object')
        job['repairs'] = plan[key]
    if manifest:
        target['workspace'] = info['id']
        home = path.parent
        backend, options, archives = workspace_files(home, info)
        # The legacy repair binary assumes SQLite and one shared pack layout.
        # Current stores must be checked against their own revision locks.
        if options.roots is not None or backend == 'blobdb':
            if key in plan:
                raise ValueError('index repairs do not apply to current stores')
            copy = scratch / 'workspace'
            shutil.copytree(home, copy)
            history, compiled = inspect_workspace(copy, backend, options, archives, scratch)
            target.update(history=history, target_digest=compiled, issues=[], ready=True)
            return
        for name in ['store', *archives]:
            shutil.copyfile(home / name, scratch / name)
        job.update(workspace=str(scratch), bridges=options.model_dump()['bridges'], archives=archives)
    output = subprocess.run([binary], input=canonical(job), stdout=subprocess.PIPE, check=True)
    result = json.loads(output.stdout)
    updated = result.pop('docs', None)
    if result.get('target_digest') is not None:
        result['target_digest'] = bytes(result['target_digest']).hex()
    target.update(result)
    if target.get('issues'):
        target['repairs'] = plan.get(key)
        for issue in target['issues']:
            span = issue['span']
            package = next(d for d in docs if d['pack']['id'] == span['pack_id'])
            section, index, *_ = span['rule'].split('.')
            issue['original'] = package[section][index]
    if not publish or not result.get('ready') or 'error' in result:
        return
    if updated != docs:
        if manifest:
            info['docs'] = updated
        else:
            info = updated
        path.write_bytes(canonical(info))
    for name in replacements(result['history']):
        (scratch / f'new-{name}').replace(home / name)
    verify_host(path, info, result)


def run(binary, root, plan, output=None, confirm=None):
    if root.is_symlink() or not root.is_dir() or not isinstance(plan, dict):
        raise ValueError('expected a v2 root and a JSON plan object')
    root = root.resolve()
    if output is not None:
        if output.is_symlink() or output.exists() or output.resolve().is_relative_to(root):
            raise ValueError('choose a new output directory outside the input')
        output = output.resolve()
    original = fingerprint(root)
    with tempfile.TemporaryDirectory(dir=output.parent if output else None) as temp:
        stage = root
        if output:
            stage = Path(temp) / 'snapshot'
            shutil.copytree(root, stage)
            stage.chmod(0o700)
            if fingerprint(stage) != original:
                raise ValueError('source changed during copy')
        report = []
        for path in targets(stage):
            target = {'path': path.relative_to(stage).as_posix(), 'ready': False}
            report.append(target)
            try:
                with tempfile.TemporaryDirectory(dir=temp) as scratch:
                    inspect_target(binary, path, plan, target, bool(output), Path(scratch))
            except (OSError, ImportError, ValueError, KeyError, TypeError, MeanwhileError, subprocess.SubprocessError) as exc:
                target.update(error=str(exc), ready=False)
        if not report or set(plan) - {t.get('plan_key') for t in report}:
            raise ValueError('no v2 targets or unused plan keys')
        if fingerprint(root) != original:
            raise ValueError('source changed during verification')
        ready = all(t.get('ready') and 'error' not in t for t in report)
        affected = any(t.get('issues') or any(replacements(t.get('history'))) for t in report)
        result = {'targets': report, 'ready': ready, 'migration_needed': affected}
        if ready and affected:
            approval = digest([str(root), original, plan, report])
            if output:
                if confirm != approval or output.exists() or output.is_symlink():
                    raise ValueError('confirmation, source, plan or output changed')
                stage.rename(output)
                result['published'] = str(output)
            else:
                result['confirmation'] = approval
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['check', 'migrate'])
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--root', type=Path, help='closed v2 deployment or owner directory')
    source.add_argument('--packs', type=Path, help='check a default blueprint tree only')
    parser.add_argument('--plan', type=Path)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--confirm')
    args = parser.parse_args()
    if args.action == 'migrate' and not (args.root and args.output and args.confirm):
        parser.error('migrate requires --root, --output and --confirm')
    if args.action == 'check' and (args.output or args.confirm):
        parser.error('check does not publish')
    try:
        binary = helper()
        plan = load(args.plan) if args.plan else {}
        if args.packs:
            docs = read_packs(args.packs)
            if not docs:
                raise ValueError('no default packs found')
            with tempfile.TemporaryDirectory() as temp:
                (Path(temp) / 'library.json').write_bytes(canonical(docs))
                result = run(binary, Path(temp), plan)
                result.pop('confirmation', None)
                result['targets'][0]['path'] = str(args.packs)
        else:
            result = run(binary, args.root, plan, args.output, args.confirm)
    except (OSError, ValueError, yaml.YAMLError, subprocess.SubprocessError) as exc:
        print(json.dumps({'error': str(exc)}, ensure_ascii=False))
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if any('error' in t for t in result['targets']):
        return 2
    if args.action == 'migrate':
        return 0 if 'published' in result else 1
    return int(result['migration_needed'] and not (args.plan and result['ready']))


if __name__ == '__main__':
    raise SystemExit(main())
