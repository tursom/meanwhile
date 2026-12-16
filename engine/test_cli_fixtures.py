"""Isolate offline CLI deployments from both the checkout and the caller's account."""

from contextlib import contextmanager
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

import user_scope


@contextmanager
def offline_environment():
    repo = Path(__file__).resolve().parents[1]
    with TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        env = {k: v for k, v in os.environ.items() if not k.startswith('STORY_')}
        env.update(STORY_MODE='single', STORY_DATA_DIR=str(root / 'data'), STORY_SAVE_BACKEND='sqlite')
        # Direct runs from engine/ also need the server package and the admin loader.
        with (patch.dict(os.environ, env, clear=True),
              patch.object(sys, 'path', [str(repo), str(repo / 'admin'), *sys.path])):
            yield root


@contextmanager
def offline_cli():
    """Bind the same user and resource snapshot for _run_cli and direct bridge calls."""
    with offline_environment(), user_scope.offline() as storage:
        from resource_library import scoped_manifests
        with scoped_manifests():
            yield storage
