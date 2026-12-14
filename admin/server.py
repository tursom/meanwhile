"""Compatibility entry point for the unified Story Engine Server."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from story_server.main import app, start  # noqa: E402,F401

if __name__ == '__main__':
    start()
