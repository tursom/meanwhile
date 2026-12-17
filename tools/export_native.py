"""Export a closed v2 store into a new private NAME.sqlite.zst or NAME.blobdb.zst.

This replaces the retired frozen-engine JSONL exporter. Only native v2 inputs
are supported. Stop writers and use trusted directories. Keep the original
blueprints/bridges separately and supply the same --options on restore with
convert_world_store.py. The archive includes all branches and private history.
"""
import argparse
import json
from pathlib import Path
import sys

if __name__ == '__main__' and not __package__:
    from launch import as_module
    as_module(__file__)
from tools.convert_world_store import convert, read_options


def export(source, target, *, options=None):
    if Path(target).suffix != '.zst':
        raise ValueError('expected a new .sqlite.zst or .blobdb.zst v2 archive')
    digest = convert(source, target, options=options)
    return {'format': 'meanwhile.store/2', 'sha256': digest}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('source', type=Path)
    parser.add_argument('target', type=Path)
    parser.add_argument('--options', type=Path, help='StoreOptions JSON or workspace manifest.json')
    args = parser.parse_args(argv)
    try:
        result = export(args.source, args.target, options=read_options(args.options))
    except Exception as exc:
        parser.exit(1, f'export failed: {exc}\n')
    print(json.dumps(result))


if __name__ == '__main__':
    sys.exit(main())
