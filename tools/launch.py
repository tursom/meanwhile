"""Resolve a source checkout's tools as modules, keeping relative file arguments intact."""
import os
from pathlib import Path
import runpy
import sys


def as_module(script: str) -> None:
    path = Path(script).resolve()
    caller = os.getcwd()
    os.chdir(path.parents[1])
    os.execv(sys.executable, [sys.executable, '-B', '-m', 'tools.launch', caller, path.stem, *sys.argv[1:]])


if __name__ == '__main__':
    caller, name = sys.argv[1:3]
    if not name.isidentifier() or name == 'launch':
        raise SystemExit('Invalid tool name')
    del sys.argv[1:3]
    os.chdir(caller)
    runpy.run_module(f'tools.{name}', run_name='__main__', alter_sys=True)
