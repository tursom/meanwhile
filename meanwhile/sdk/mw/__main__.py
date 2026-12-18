"""Export one .mw blueprint as JSON or check it with the native compiler."""
import argparse
import json
from pathlib import Path
import sys

from ..sources import read_document
from . import compile_mw, parse_mw


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog='python -m meanwhile.sdk.mw', description=__doc__)
    parser.add_argument('file', type=Path, help='UTF-8 .mw source file')
    parser.add_argument('--check', action='store_true', help='compile instead of exporting JSON')
    parser.add_argument('--dep', '--dependency', type=Path, action='append', default=[], metavar='FILE',
                        help='dependency for --check (.mw, YAML or JSON); repeat for each file')
    args = parser.parse_args(argv)
    if args.dep and not args.check:
        parser.error('--dep requires --check')

    try:
        source = args.file.read_text(encoding='utf8')
        if args.check:
            dependencies = [read_document(path) for path in args.dep]
            compile_mw(source, filename=str(args.file), dependencies=dependencies)
        else:
            doc = parse_mw(source, filename=str(args.file))
            print(json.dumps(doc, ensure_ascii=False, allow_nan=False, indent=2))
    except (OSError, ValueError, ImportError) as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
