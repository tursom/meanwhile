"""Offline conversion uses the real v2 package compiler and writes only after validation."""
import json
import subprocess
import sys

import pytest

from meanwhile.contracts.packaging import parse_manifest, serialize
from meanwhile.sdk import Blueprint, field, statement
from registry.backend.worker import compile_packages
from tools import convert_content as tool


def write(root, name, data):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data if isinstance(data, str) else serialize(data), encoding='utf-8')
    return path


def collection(root):
    return {path.parent.name: parse_manifest(path.read_text(encoding='utf-8'))
            for path in root.glob('*/package.yaml')}


def test_story_conversion(tmp_path):
    source, output = tmp_path / 'old', tmp_path / 'new'
    card = write(source, 'characters/anna.yaml', dict(schema_version=1, id='anna', identity={'name': '安娜'}))
    original = card.read_bytes()
    write(source, 'worlds/old-town/world.yaml', dict(name='旧城', overrides={'anna': {'tags': ['访客']}}))
    write(source, 'worlds/old-town/scenes.yaml', dict(scenes={'hall': {'name': '门厅'}}, passages={}))
    lore = dict(comment='晨钟', content='七点响起', key=['钟'], constant=False, order=1, disable=False)
    write(source, 'worlds/old-town/lorebook.json', {'entries': {'1': lore}})
    write(source, 'stories/bells.yaml', dict(name='钟声', world='old-town', cast={'visitor': 'anna'},
          initial_control='visitor', default_start='morning', starts={'morning': {'scene': 'hall'}}))
    cmd = [sys.executable, '-B', tool.__file__, source, output]
    subprocess.run(cmd, cwd=tmp_path, check=True)
    packs = collection(output)
    assert set(packs) == {'narrative', 'old_town', 'shared'}
    assert compile_packages(packs).startswith('meanwhile_v2:')
    assert packs['old_town']['dependency_ids'] == {k: packs[k]['package_id'] for k in ('narrative', 'shared')}
    data = {r['id']: r['data'] for r in packs['old_town']['resources']}
    assert data['old_town.Story']['cast'] == {'visitor': 'shared.anna'}
    assert data['old_town.Story']['world'] == 'old_town.World'
    assert data['old_town.World']['overrides'] == {'shared.anna': {'tags': ['访客']}}
    assert data['old_town.Lore1'] == lore
    assert card.read_bytes() == original
    assert subprocess.run(cmd, cwd=tmp_path, capture_output=True).returncode != 0
    assert collection(output) == packs


def test_blueprint_closure_and_preserved_package_ids(tmp_path):
    source, output = tmp_path / 'old', tmp_path / 'new'
    base = Blueprint('base', 2).component('Meter', target='node', fields={'amount': field('int')})
    app = Blueprint('app').require('base', 2).query('Read', params={'item': 'ref(node)'}, body=[
        statement('project', fields={'amount': 'get(item, base.Meter.amount)'})])
    write(source, 'packages/base.blueprint.json', base.document())
    write(source, 'views/app.blueprint.json', app.document())
    tool.convert(source, output)
    packs = collection(output)
    assert packs['app']['resources'][0]['data'] == app.document()
    assert packs['base']['version'] == '2.0.0'
    assert packs['app']['dependency_ids'] == {'base': packs['base']['package_id']}
    # Export already-versioned inputs verbatim, including their UUID bindings.
    for name, pack in packs.items():
        write(tmp_path / 'again', f'content/{name}/package.yaml', pack)
    tool.convert(tmp_path / 'again', tmp_path / 'copy')
    assert collection(tmp_path / 'copy') == packs
    packs['app']['dependency_ids']['base'] = packs['narrative']['package_id']
    write(tmp_path / 'again', 'content/app/package.yaml', packs['app'])
    with pytest.raises(ValueError):
        tool.convert(tmp_path / 'again', tmp_path / 'bad')
    assert not (tmp_path / 'bad').exists()


def test_new_bindings_on_existing_v2_package(tmp_path):
    source = tmp_path / 'source'
    original = dict(format='meanwhile.package/2', id='town', version='1.0.0', resources=[],
                    package_id='ca526c28-63a8-4ff8-aba9-c741c9e135bf')
    write(source, 'content/town/package.yaml', original)
    write(source, 'content/weather/package.yaml', dict(id='weather', version='1.0.0', resources=[]))
    write(source, 'worlds/town/world.yaml', dict(name='小镇', content=['weather']))
    write(source, 'worlds/town/scenes.yaml', dict(scenes={}, passages={}))
    write(source, 'worlds/town/lorebook.json', {'entries': {}})
    tool.convert(source, tmp_path / 'new')
    packs = collection(tmp_path / 'new')
    assert packs['town']['package_id'] == original['package_id']
    assert packs['town']['dependency_ids'] == {k: packs[k]['package_id'] for k in ('weather', 'narrative')}


@pytest.mark.parametrize('name,invalid', [
    ('characters/anna.yaml', 'schema_version: 1\nid: anna\nid: anna'),
    ('characters/anna.yaml', 'schema_version: 1\nid: anna\nidentity: &x {name: 安娜}\nappearance: *x'),
    ('characters/anna.yaml', '!!python/object/apply:os.system [invalid]'),
    ('characters/anna.yaml', dict(schema_version=True, id='anna', identity={'name': '安娜'})),
    ('characters/anna.yaml', dict(schema_version=1, id='../../escape', identity={'name': '安娜'})),
    ('characters/anna.yaml', dict(schema_version=1, id='anna', identity={'name': '安娜'}, execute=True)),
    ('packages/old.ir.json', {'ir': 'story.types/1'}),
    ('packages/base.blueprint.json', '{"pack": {}, "pack": {}}'),
    ('rulesets/old.ir.json', {'ir': 'story.rules/1'}),
    ('views/old.ir.json', {'ir': 'story.views/1'}),
    ('packages/base.blueprint.json', Blueprint('base').require('missing').document()),
    ('packages/base.blueprint.json', Blueprint('base').require('base').document()),
    ('rulesets/bad.blueprint.json', Blueprint('bad').action('Unsafe', required_perm='write',
        body=[statement('execute', source='ignored')]).document()),
    ('packages/base.blueprint.json', Blueprint('base').component('Bad', target='node',
        fields={'n': field('int', default='not an int')}).document()),
    ('content/bad/package.yaml', dict(id='bad', version='1.0.0', resources=[dict(
        id='bad.Unknown', type='core.RuleSet', data={})])),
])
def test_rejects_without_partial_output(tmp_path, name, invalid):
    source, output = tmp_path / 'source', tmp_path / 'output'
    write(source, name, invalid)
    with pytest.raises(ValueError):
        tool.convert(source, output)
    assert not output.exists()
