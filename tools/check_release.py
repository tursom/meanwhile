"""Check the tag, pinned native dependencies, and the exact PyPI upload set."""
import argparse
from email.parser import BytesParser
from pathlib import Path
import re
import tomllib
from zipfile import ZipFile


def require(condition, message):
    if not condition:
        raise SystemExit(message)


def check_versions(tag):
    project = tomllib.loads(Path('pyproject.toml').read_text('utf8'))['project']
    cargo = tomllib.loads(Path('native/v2/Cargo.toml').read_text('utf8'))
    version = project['version']
    require(tag is None or tag == 'v' + version, f'Expected tag v{version}, got {tag}')
    notes = Path('docs/release-notes.md').read_text('utf8')
    require(f'meanwhile-server=={version}' in notes, 'Update the installation command in the release notes')
    require(cargo['workspace']['package']['version'] == version, 'Rust and Python versions differ')
    for name in ('meanwhile-mwc', 'meanwhile-v2'):
        require(f'{name}=={version}' in project['dependencies'], f'Pin {name} to {version}')
    return version


def check_pack_resources(wheel):
    prefix = 'meanwhile/resources/packs/'
    root = Path('packs')
    sources = {path for pattern in ('*/*/blueprint.mw', '*/*/blueprint.yaml', '*/*/studio.yaml')
               for path in root.glob(pattern)}
    for manifest in root.glob('*/*/pack.toml'):
        sources.add(manifest)
        sources.update(manifest.parent.glob('*.mw'))
    for manifest in root.glob('*/*/views/*/manifest.json'):
        sources.update((manifest, manifest.with_name('index.html')))
    expected = {prefix + path.relative_to(root).as_posix(): path for path in sources}
    actual = {name for name in wheel.namelist() if name.startswith(prefix)}
    require(actual == expected.keys(), f'Unexpected or missing pack files: {sorted(actual ^ expected.keys())}')
    for name, source in expected.items():
        require(wheel.read(name) == source.read_bytes(), f'Unexpected resource: {source}')


def check_wheels(directory, version):
    expected = {('meanwhile_server', 'py3-none-any')}
    for platform in ('manylinux_2_28_x86_64', 'macosx_arm64', 'win_amd64'):
        expected.add(('meanwhile_v2', f'cp310-abi3-{platform}'))
        expected.add(('meanwhile_mwc', f'py3-none-{platform}'))
    for path in sorted(directory.iterdir()):
        require(path.is_file() and path.suffix == '.whl', f'Unexpected file: {path}')
        require(path.stat().st_size <= 100 * 1024**2, f'Over PyPI file limit: {path}')
        name, ver, tags = path.stem.split('-', 2)
        key = name, re.sub(r'macosx_\d+_\d+_arm64$', 'macosx_arm64', tags)
        require(ver == version and key in expected, f'Unexpected wheel: {path}')
        expected.remove(key)
        with ZipFile(path) as wheel:
            info = f'{name}-{version}.dist-info/'
            meta = BytesParser().parsebytes(wheel.read(info + 'METADATA'))
            require(meta['Name'].replace('-', '_') == name and meta['Version'] == version,
                    f'Bad metadata: {path}')
            require(info + 'licenses/LICENSE' in wheel.namelist(), f'Missing license: {path}')
            if name == 'meanwhile_server':
                for file in wheel.namelist():
                    require(file.startswith((info, 'meanwhile/')) and '/tests/' not in file
                            and not file.endswith(('vectors.yaml', '.pyc', '.map', '.env', '.sqlite')),
                            f'Unexpected server file: {file}')
                check_pack_resources(wheel)
        print(path.name)
    require(not expected, f'Missing wheels: {expected}')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--tag')
    parser.add_argument('--dist', type=Path)
    args = parser.parse_args()
    version = check_versions(args.tag)
    if args.dist:
        check_wheels(args.dist, version)
