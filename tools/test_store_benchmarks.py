"""Small real v2 workloads, including the corpus shared with the release runner."""
import hashlib
import io
import json
from pathlib import Path
import runpy
import subprocess
import sys

import pytest

from tools import bench_world_store as bench


TOOLS = Path(__file__).resolve().parent


def test_release_fixture_is_still_byte_compatible():
    runner = TOOLS.parent / 'native/v2/crates/store/examples/bench_world_store_v2.py'
    fixture = runpy.run_path(str(runner))['fixture']
    assert bench.CASES == {'story': 100, 'turn': 2000, 'large': 1000, 'bulk': 1024}
    assert bench.sample(range(1000, 101000, 1000)) == {'p50': 50, 'p95': 95, 'p99': 99}
    for case, sha in [('turn', 'bb43b3b475491e6f773844e188dd553717bb4afeb6fcdcc077c3084d48707907'),
                      ('large', '7766c706391b1956c0b1b4ff762a62f882b899e60779795a61fa641b9f222790')]:
        stream = io.BytesIO()
        assert fixture(stream, case, 2, 3) == sum(len(bench.command(case, i).encode()) for i in (1, 2))
        assert stream.getvalue()[8:40].hex() == sha
        assert hashlib.sha256(bench.command(case, 1).encode()).hexdigest() == sha


def run(tmp_path, name, *args):
    command = [sys.executable, '-B', TOOLS / f'bench_{name}.py', '--root', tmp_path, *args]
    output = subprocess.check_output(command, cwd=tmp_path, text=True)
    assert not list(tmp_path.iterdir())
    return [json.loads(line) for line in output.splitlines()]


@pytest.mark.parametrize('case', bench.CASES.keys())
def test_commit_reopen_random_reads(tmp_path, case):
    for backend in bench.BACKENDS:
        row = bench.worker(tmp_path / backend, backend, case, 2, 5)
        assert row['request_bytes'] > 0 and row['commits'] == 2 and row['reads'] == 5
        assert row['read_us']['p99'] >= row['read_us']['p50'] > 0


def test_interleaved_handles(tmp_path):
    rows = run(tmp_path, 'open_stores', '--sizes', '1', '2', '--count', '2', '--repeat', '1')
    assert [row['backend'] for row in rows] == ['sqlite', 'blobdb']
    for row in rows:
        assert [(s['stores'], s['reads']) for s in row['stages']] == [(1, 2), (2, 4)]
        assert row['stages'][-1]['fds'] > row['closed']['fds']


def test_timeline_initial_revision_and_partial_last_page(tmp_path):
    row, = run(tmp_path, 'timeline', '--sizes', '1')
    assert row['nodes'] == 1 and row['backend'] == 'sqlite'
    rows = run(tmp_path, 'timeline_backends', '--sizes', '259', '--opens', '2')
    assert [(row['backend'], row['open_number']) for row in rows] == [
        ('sqlite', 1), ('sqlite', 2), ('blobdb', 1), ('blobdb', 2)]
    assert all(row['nodes'] == 259 and row['scan_ms'] > 0 and row['verify_ms'] > 0 for row in rows)
