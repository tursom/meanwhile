"""Check the public links and entry points of the investigation catalogue together."""
from pathlib import Path
import re

from meanwhile.apps.core.studio_assets import presets
from meanwhile.sdk.mw import read_packs


ROOT = Path(__file__).resolve().parents[3]
BOOKS = ROOT / 'examples/investigation'


def test_investigation_catalogue():
    library = {p['pack']['id']: p for p in read_packs(ROOT / 'packs')}
    warnings = []
    desks = {s['id']: s for s in presets(ROOT / 'packs', set(library), warnings)}
    assert not warnings
    catalogue = (BOOKS / 'README.md').read_text(encoding='utf-8')
    indexed = set()
    for row in catalogue.splitlines():
        if not row.startswith('| '):
            continue
        match = re.search(r'`(story\.([a-z0-9_]+))`', row)
        if not match:
            continue
        key, slug = match.groups()
        assert key not in indexed
        indexed.add(key)
        for filename in ('players.md', 'README.md'):
            assert f']({slug}/{filename})' in row and (BOOKS / slug / filename).is_file()
        if not re.match(r'^\| \d+ \|', row):
            continue  # The two earlier stories have their own opening forms.
        title = row.split('|')[2].split(' · ')[0].strip()
        pack = library[key]
        assert pack['actions']['开局']['params'] == {'调查员': 'ref(node)', '姓名': 'str'}, key
        assert pack['actions']['开局']['required_perm'] == 'author'
        config = desks[key]
        assert config['match_packs'] == [key]
        desk = config['workspace']
        page = desk['pages'][desk['default_tabs'][0]['page']]
        assert title in page['title'], key
        start = config['actions'][page['toolbar'][0]]
        assert start['op'] == key + '.开局' and start['label'] == '开局'
        actor = start['defaults']['调查员']
        if actor.startswith('$'):
            actor = config['variables'][actor[1:]]['default']
        assert actor == 'investigator' and start['defaults']['姓名']
        assert {a['op'] for a in config['actions'].values()} >= {f'{key}.{op}' for op in pack['actions']}
        sources = {m['source']['op'] for m in config['modules'].values() if m['kind'] == 'query'}
        assert {'rules.investigation.人物', 'rules.investigation.记录'} <= sources, key
        assert {f'{key}.{view}' for view in pack['views']} <= sources, key
    assert indexed == {key for key, pack in library.items() if key.startswith('story.') and
                       any(d['id'] == 'rules.investigation' for d in pack.get('requires', []))}
