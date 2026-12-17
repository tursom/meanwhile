"""Serve the production bundle and the real HTTP API on one private listener."""
import os
from pathlib import Path
import subprocess
import sys

from meanwhile.server.testing import ephemeral_server
from web.serve import mount_studio


def main():
    web = Path(__file__).resolve().parents[1]
    with ephemeral_server(mode='multi') as service:
        mount_studio(service.app)
        return subprocess.call(['node', 'node_modules/@playwright/test/cli.js', 'test', *sys.argv[1:]],
                               cwd=web, env={**os.environ, 'STUDIO_TEST_URL': service.url})


if __name__ == '__main__':
    sys.exit(main())
