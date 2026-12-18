"""Offline config/3 to config/4 upgrade of a closed v2 owner or deployment backup (Linux)."""
import argparse
from contextlib import ExitStack, contextmanager
import json
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory

from meanwhile.apps.core.local import LocalWorkspaces
from meanwhile.apps.core.workspace import MeanwhileError, canonical, digest
from tools.convert_world_store import _folders, _lock, _present, _publish_blob, _sync
from tools.v2_index_upgrade import fingerprint, helper, load, targets, workspace_files
from tools.v2_workspace_check import inspect_workspace


@contextmanager
def snapshot(root, output):
    """Only open native handles on a private, verified copy, even during check."""
    if '..' in root.parts or not root.is_dir() or root.is_symlink():
        raise ValueError('expected a closed owner or deployment directory')
    if output and ('..' in output.parts or _present(output) or output.is_relative_to(root)):
        raise ValueError('choose a new output directory outside the input')
    parent = output.parent if output else root.parent
    paths = (root / 'workspaces', parent / 'staging')
    folders, leases = _folders(paths)
    with ExitStack() as locks:
        for _, folder in sorted(folders.items()):
            _lock(locks, folder, directory=True)
        before = fingerprint(root)
        for lease in sorted(set(leases) | set(root.rglob('.writer'))):
            _lock(locks, lease)
        for marker in root.rglob('WORLDSTORE'):
            _lock(locks, marker, shared=True)
        with TemporaryDirectory(dir=parent, prefix='.blueprint-') as temp:
            stage = Path(temp) / 'snapshot'
            shutil.copytree(root, stage)
            stage.chmod(0o700)
            if fingerprint(stage) != before:
                raise ValueError('source changed during copy')
            yield stage, before
            if output:
                for directory, _, names in stage.walk(top_down=False):
                    for name in names:
                        path = directory / name
                        path.chmod(0o600)
                        _sync(path)
                    directory.chmod(0o700)
                    _sync(directory)
            if _folders(paths) != (folders, leases) or fingerprint(root) != before:
                raise ValueError('source changed during verification')
            if output:
                _publish_blob(stage, output)  # renameat2(RENAME_NOREPLACE), including directories
                _sync(parent)


def convert_workspace(binary, path, scratch):
    info = load(path)
    home = path.parent
    backend, options, archives = workspace_files(home, info)
    converted = options.roots is None
    if converted:
        # Move only staged files. Native recovery, upgrade and archive unpacking
        # may all write to their input paths. No credentials go to the helper.
        for name in ['store', *archives]:
            (home / name).rename(scratch / name)
        job = dict(docs=info['docs'], backend=backend, bridges=options.model_dump()['bridges'], archives=archives)
        result = subprocess.run([binary], cwd=scratch, input=canonical(job), capture_output=True, check=True)
        report = json.loads(result.stdout)
        if 'error' in report:
            raise ValueError(f'config/3 conversion failed ({report["error"]})')
        roots = sorted(doc['pack']['id'] for doc in info['docs'])
        if roots != report['roots'] or sorted(report['archives']) != archives:
            raise ValueError('inconsistent conversion result')
        for name in ['store', *archives]:
            (scratch / f'new-{name}').rename(home / name)
        info.update(roots=roots, roots_origin='legacy_preserved')
        path.write_bytes(canonical(info))
        options = LocalWorkspaces.store_options(load(path))
    else:
        # A BlobDB open rotates files. Preserve already upgraded workspaces
        # byte-for-byte in a mixed deployment, even during actual publication.
        home = shutil.copytree(home, scratch / 'current')
    # Reopen through the same extension used by the host. Restore every cold
    # archive into a new store, even if it has a different branch catalog.
    history, compiled = inspect_workspace(home, backend, options, archives, scratch, converted=converted)
    if converted:
        if bytes(report['digest']).hex() != compiled:
            raise ValueError('installed extension and migration compiler disagree')
        for name in ['store', *archives]:
            native = report['store'] if name == 'store' else report['archives'][name]
            actual = history['store'] if name == 'store' else history['archives'][name]
            if actual['locks'] != 1 or any(actual[key] != native[key] for key in (
                    'format', 'branches', 'legacy', 'revisions')):
                raise ValueError('converted history changed on cold verification')
            actual.update(receipts=native['receipts'], outbox=native['outbox'])
    for item in (history['store'], *history['archives'].values()):
        item['branches'] = len(item['branches'])
    return dict(converted=converted, backend=backend, history=history, pack_digest=compiled)


def run(binary, root, output=None, confirm=None):
    root = root.absolute()
    output = output.absolute() if output else None
    with snapshot(root, output) as (stage, original):
        report = []
        for path in targets(stage):
            if path.name == 'library.json':
                continue
            with TemporaryDirectory(dir=stage.parent) as scratch:
                result = convert_workspace(binary, path, Path(scratch))
            report.append(dict(path=path.relative_to(stage).as_posix(), **result))
        if not report:
            raise ValueError('no workspace manifests found')
        needed = any(item['converted'] for item in report)
        result = dict(ready=True, migration_needed=needed, targets=report)
        token = digest(['meanwhile/config4-upgrade/v1', str(root), original, report])
        if output:
            if not needed or confirm != token:
                raise ValueError('no conversion needed or confirmation changed')
            result['published'] = str(output)
        elif needed:
            result['confirmation'] = token
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['check', 'migrate'])
    parser.add_argument('--root', type=Path, required=True, help='stopped v2 backup')
    parser.add_argument('--output', type=Path, help='new directory outside the backup')
    parser.add_argument('--confirm', help='confirmation digest returned by check')
    args = parser.parse_args(argv)
    if args.action == 'migrate' and not (args.output and args.confirm):
        parser.error('migrate requires --output and --confirm')
    if args.action == 'check' and (args.output or args.confirm):
        parser.error('check does not publish')
    try:
        result = run(helper('v2-blueprint-upgrade'), args.root, args.output, args.confirm)
    except (OSError, ImportError, KeyError, TypeError, ValueError, MeanwhileError, subprocess.SubprocessError) as exc:
        # In particular, validation errors may quote input including private rows.
        reason = str(exc) if type(exc) is ValueError else type(exc).__name__
        print(json.dumps({'ready': False, 'error': reason}, ensure_ascii=False))
        return 2
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return int(args.action == 'check' and result['migration_needed'])


if __name__ == '__main__':
    raise SystemExit(main())
