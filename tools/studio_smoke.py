"""Run the production Studio build and real ephemeral-server browser suite."""
from pathlib import Path
import subprocess
import sys


if __name__ == '__main__':
    root = Path(__file__).resolve().parents[1]
    subprocess.run(['npm', '--prefix', 'web', 'run', 'build'], cwd=root, check=True)
    sys.exit(subprocess.call([sys.executable, '-m', 'web.e2e.serve', *sys.argv[1:]], cwd=root))
