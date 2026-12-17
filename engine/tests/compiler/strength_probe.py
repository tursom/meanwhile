"""D28: query-scoped strength reuse and a test-only, bounded Native bridge."""

from contextlib import contextmanager
from functools import cache
import importlib.util
import json
from pathlib import Path
from unittest.mock import patch

from domains import experience
from runtime import game, recall


MODES = tuple(f'late_{variant}{path}' for path in ('index', 'scan') for variant in ('', 'memo_', 'batch_'))
LIBRARY = Path(__file__).resolve().parents[3] / 'native/target/release/examples/libretention_batch.so'


@cache
def bridge():
    spec = importlib.util.spec_from_file_location('retention_batch', LIBRARY)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.batch


def evaluate(rows, turn, minute):
    request = dict(rows=rows, turn=turn, minute=minute, policy=experience._POLICY)
    values = json.loads(bridge()(json.dumps(request, ensure_ascii=False, allow_nan=False, separators=(',', ':'))))
    if len(values) != len(rows) or any(type(v) is not int for v in values):
        raise ValueError('invalid retention results')
    return values


def identity(row, turn, minute):
    # Same immutable node, actor generation and policy during one relevant().
    # The gist adapter can change cues and words but not the metric inputs.
    if 'seq' not in row:
        return None  # A page ceiling is not an observation.
    fields = (row['seq'], turn, minute, row.get('strengthened_turn', row.get('turn')),
              row.get('last_strengthened'), row.get('base'), row.get('stability'))
    return fields if all(type(n) is int for n in fields) else None


@contextmanager
def reuse(batched):
    relevant, top, read, scalar = game.relevant, recall.top, recall._read, experience._retention

    def query(view, who, features, recent, **options):
        scores = {}

        def memo(row, turn, minute):
            key = identity(row, turn, minute)
            if key is None:
                return scalar(row, turn, minute)
            if key not in scores:
                scores[key] = scalar(row, turn, minute)
            return scores[key]

        def page(*args, **kwargs):
            # Called only inside top(), after page authorization and budget checks.
            rows = list(read(*args, **kwargs))
            turn, minute = view.hot['tracking']['turn'], view.now
            missing = {}
            for path, row in rows:
                key = identity(row, turn, minute)
                if path not in recent and key is not None and key not in scores:
                    missing[key] = row
            if missing:
                values = evaluate(list(missing.values()), turn, minute)
                scores.update(zip(missing, values, strict=True))
            return rows

        def rank_pages(*args, **kwargs):
            if not batched:
                return top(*args, **kwargs)
            with patch.object(recall, '_read', page):
                return top(*args, **kwargs)

        with patch.object(experience, '_retention', memo), patch.object(recall, 'top', rank_pages):
            return relevant(view, who, features, recent, **options)

    with patch.object(game, 'relevant', query):
        yield


@contextmanager
def trace_calls():
    native, batch = experience._native, evaluate
    counts = dict(scalar=0, batches=0, batched_rows=0, project=0)

    def counted(op, **kwargs):
        if op == 'retention':
            counts['scalar'] += 1
        elif op == 'project':
            counts['project'] += 1
        return native(op, **kwargs)

    def traced(rows, turn, minute):
        counts['batches'] += 1
        counts['batched_rows'] += len(rows)
        return batch(rows, turn, minute)

    with patch.object(experience, '_native', counted), patch(__name__ + '.evaluate', traced):
        yield counts
