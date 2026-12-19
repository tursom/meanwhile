"""Check the public links and entry points of the investigation catalogue together."""
from pathlib import Path
import re

from meanwhile.apps.core.studio_assets import presets
from meanwhile.sdk.mw import read_packs


ROOT = Path(__file__).resolve().parents[3]
BOOKS = ROOT / 'examples/investigation'


def check_desk_labels(config, library):
    labels = config['labels']
    for op, label in labels['ops'].items():
        pack, name = op.rsplit('.', 1)
        spec = library[pack].get('actions', {}).get(name) or library[pack]['views'][name]
        assert label and set(spec.get('params', {})) <= labels['params'].keys(), op
    for action in config['actions'].values():
        assert action['op'] in labels['ops']
    for module in config['modules'].values():
        if module['kind'] != 'query':
            continue
        op = module['source']['op']
        assert op in labels['ops']
        pack, name = op.rsplit('.', 1)
        fields = library[pack]['views'][name]['body'][-1]['fields']
        viz = module['viz']
        for column in viz.get('fields', viz.get('columns', [])):
            assert column['label'] and column['field'] in fields, op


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
        config = desks[key]
        check_desk_labels(config, library)
        for filename in ('players.md', 'README.md'):
            assert f']({slug}/{filename})' in row and (BOOKS / slug / filename).is_file()
        if not re.match(r'^\| \d+ \|', row):
            continue  # The two earlier stories have their own opening forms.
        title = row.split('|')[2].split(' · ')[0].strip()
        pack = library[key]
        assert pack['actions']['Start']['params'] == {'investigator': 'ref(node)', 'name': 'str'}, key
        assert pack['actions']['Start']['required_perm'] == 'author'
        assert config['match_packs'] == [key]
        desk = config['workspace']
        page = desk['pages'][desk['default_tabs'][0]['page']]
        assert title in page['title'], key
        start = config['actions'][page['toolbar'][0]]
        assert start['op'] == key + '.Start' and start['label'] == '开局'
        actor = start['defaults']['investigator']
        if actor.startswith('$'):
            actor = config['variables'][actor[1:]]['default']
        assert actor == 'investigator' and start['defaults']['name']
        assert {a['op'] for a in config['actions'].values()} >= {f'{key}.{op}' for op in pack['actions']}
        sources = {m['source']['op'] for m in config['modules'].values() if m['kind'] == 'query'}
        assert {'rules.investigation.Profile', 'rules.investigation.CheckHistory'} <= sources, key
        assert {f'{key}.{view}' for view in pack['views']} <= sources, key
    assert indexed == {key for key, pack in library.items() if key.startswith('story.') and
                       any(d['id'] == 'rules.investigation' for d in pack.get('requires', []))}
