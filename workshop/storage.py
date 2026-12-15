"""Shared local Workshop index connection."""

from contextlib import contextmanager
import os
from pathlib import Path
import sqlite3


@contextmanager
def index():
    home = Path(os.getenv('STORY_WORKSHOP_HOME') or Path.home() / '.local/share/meanwhile/workshop')
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    db = sqlite3.connect(home / 'index.sqlite', timeout=10, isolation_level=None)
    try:
        db.row_factory = sqlite3.Row
        db.execute('CREATE TABLE IF NOT EXISTS registry_sources (name TEXT PRIMARY KEY, url TEXT NOT NULL)')
        yield db
    finally:
        db.close()
