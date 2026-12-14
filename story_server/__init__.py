"""Shared game and administration service."""

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
# The standalone CLI and the Admin bridge import the same engine modules by name.
for folder in ('admin', 'engine'):
    path = str(ROOT / folder)
    if path not in sys.path:
        sys.path.insert(0, path)
