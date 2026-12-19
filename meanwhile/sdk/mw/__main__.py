"""Compatibility entry point; the command line is implemented by Rust mwc."""
import subprocess
import sys

from . import executable


def main(argv=None) -> int:
    try:
        return subprocess.call([executable(), *(sys.argv[1:] if argv is None else argv)])
    except OSError as exc:
        print(exc, file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
