"""Build mw once; give every guide scenario a disposable listener and private session tree."""
import json
import subprocess

import pytest

from meanwhile.server.testing import ephemeral_server
from meanwhile.server.testing_story import client


@pytest.fixture
def server():
    with ephemeral_server(mode='multi') as service:
        yield service


@pytest.fixture
def mw_client(server, tmp_path):
    def connect(workspace, *purposes, session='default', token=None):
        env = dict(MW_URL=server.url, MW_WORKSPACE=workspace, MW_BRANCH='main', MW_SESSION=session,
                   MW_SESSION_DIR=str(tmp_path / 'sessions'), MW_TOKEN=token or server.tokens['game'])
        env.update({f'MW_{purpose.upper()}_TOKEN': server.tokens[purpose] for purpose in purposes})

        def run(*args, human=False, error=None):
            flags = [] if human else ['--json']
            proc = subprocess.run([client(), *flags, *args], env=env, cwd=tmp_path, input='', timeout=20,
                                  capture_output=True, encoding='utf8')
            if any(t in proc.stdout + proc.stderr for t in (*server.tokens.values(), env['MW_TOKEN'])):
                raise AssertionError('credential in mw response')
            if error:
                assert proc.returncode and not proc.stdout and error in proc.stderr, proc.stderr
                return proc.stderr
            assert proc.returncode == 0 and not proc.stderr, proc.stderr
            assert '"approval":' not in proc.stdout
            return proc.stdout if human else json.loads(proc.stdout)

        return run
    return connect
