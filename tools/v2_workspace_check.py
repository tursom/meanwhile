"""Cold verification on disposable copies only, using the installed native host."""
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from meanwhile.apps.core.native import NativeEngine
from meanwhile.apps.core.workspace import MeanwhileError
from meanwhile.contracts import ErrorCode, StoreOptions


@contextmanager
def opened(uri, options):
    import meanwhile_v2
    import msgpack
    engine = NativeEngine(meanwhile_v2, msgpack)
    engine.open('store', uri, options)
    try:
        yield engine
    finally:
        engine.close('store')


def require_existing_copy(uri, options):
    """Only for disposable hot copies. Never call this on the original."""
    # open_store also creates genesis in an empty KV container. Until there
    # is an open-existing entry point, require the opposite format to fail
    # with VERSION_CONFLICT first. If it succeeds, discard the whole copy.
    opposite = StoreOptions(roots=[] if options.roots is None else None)
    try:
        with opened(uri, opposite):
            pass
    except MeanwhileError as exc:
        if exc.code != ErrorCode.VERSION_CONFLICT:
            raise
        return
    raise MeanwhileError(ErrorCode.VERSION_CONFLICT, 'empty store or mismatched manifest format')


def _lineage(engine, branch, seen):
    cursor = None
    while True:
        page = engine.manage('store', dict(cmd='timeline', branch=branch, cursor=cursor, limit=256))
        for entry in page['entries']:
            at = int(entry['revision'])
            if at in seen:
                return  # Shared ancestors were already checked on another branch.
            seen.add(at)
            yield at
        cursor = page['next_cursor']
        if cursor is None:
            return


def inspect_history(engine, options):
    """Walk real ancestors including gaps and sibling-only revisions."""
    branches = engine.manage('store', {'cmd': 'list_branches'})['branches']
    locked = options.roots is not None
    revisions, locks = set(), set()
    for branch in branches:
        for at in _lineage(engine, branch, revisions):
            if locked:
                # Resolving state also compiles and checks the revision's actual layout.
                state = engine.blueprint('store', dict(cmd='blueprint_state', branch=branch, at=at))
                if state['revision'] != at or not state['supported']:
                    raise ValueError('missing revision blueprint lock')
                locks.add(state['lock_id'])
    if 0 not in revisions:
        raise ValueError('missing genesis revision')
    return dict(format='config/4' if locked else 'config/3', legacy=False, branches=branches,
                revisions=len(revisions), locks=len(locks))


def inspect_workspace(home, backend, options, archives, scratch, *, converted=False):
    uri = f'{backend}:{home / "store"}'
    if not converted:
        require_existing_copy(uri, options)
    with opened(uri, options) as engine:
        if options.roots is not None and not converted:
            # Native config/4 restore verifies all child pages, receipts and
            # outbox records, including data untouched by lock resolution.
            # convert_copy has already performed this check for new outputs.
            with TemporaryDirectory(dir=scratch) as temp:
                archive = str(Path(temp) / 'check.zst')
                engine.manage('store', dict(cmd='archive', archive_path=archive))
                engine.manage('store', dict(cmd='restore', archive_path=archive, target_uri=f'sqlite:{temp}/check'))
        store = inspect_history(engine, options)
        digest = bytes(engine.compile_blueprint(options.docs)['pack_digest']).hex()
        cold = {}
        for name in archives:
            with TemporaryDirectory(dir=scratch) as temp:
                uri = f'{backend}:{Path(temp) / "restored"}'
                engine.manage('store', dict(cmd='restore', archive_path=str(home / name), target_uri=uri))
                with opened(uri, options) as restored:
                    cold[name] = inspect_history(restored, options)
    return {'store': store, 'archives': cold}, digest
