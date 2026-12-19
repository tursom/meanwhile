"""Exercise pack discovery and the public .mw module with synthetic blueprints."""
import json
import subprocess
import sys

import pytest

from meanwhile.apps.core.local import read_packs
from meanwhile.sdk import Blueprint, compile_blueprint, field


BASE = '''
format: meanwhile.blueprint/2
pack: {id: demo.base, version: 1}
components:
  Flag:
    target: node
    fields: {on: {type: bool, default: false}}
occurrences:
  Changed: {fields: {item: ref(node)}}
reactions:
  - on: Changed
    body: []
'''
LABEL = '''pack demo.label @1
use demo.base @1
component Label on node requires demo.base::Flag { name: str = "样例" }
'''


def write(path, source):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding='utf8')
    return path


def cli(*args):
    return subprocess.run([sys.executable, '-m', 'meanwhile.sdk.mw', *args],
                          capture_output=True, encoding='utf8', timeout=15)


def test_read_packs_rejects_both_sources_before_parsing(tmp_path):
    package = tmp_path / 'demo' / 'ambiguous'
    write(package / 'blueprint.mw', 'invalid')
    write(package / 'blueprint.yaml', '[')
    with pytest.raises(ValueError) as error:
        read_packs(tmp_path)
    message = str(error.value)
    assert str(package) in message and 'blueprint.yaml' in message and 'blueprint.mw' in message


def test_read_packs_yaml_preserves_on_and_ignores_other_paths(tmp_path):
    write(tmp_path / 'demo/base/blueprint.yaml', BASE)
    write(tmp_path / 'demo/base/blueprint.mw.bak', 'invalid')
    write(tmp_path / 'demo/blueprint.mw', 'invalid')
    write(tmp_path / 'demo/base/nested/blueprint.mw', 'invalid')
    doc, = read_packs(tmp_path)
    assert doc['reactions'][0]['on'] == 'Changed'
    assert doc['components']['Flag']['fields']['on']['default'] is False
    assert 'demo.base.Flag' in compile_blueprint([doc]).schemas


def test_read_packs_mixed_order_and_yaml_interop(tmp_path):
    consumer = Blueprint('demo.consumer').require('demo.label').document()
    write(tmp_path / 'b/first/blueprint.yaml', json.dumps(consumer))
    write(tmp_path / 'a/second/blueprint.mw', LABEL)
    write(tmp_path / 'a/first/blueprint.yaml', BASE)
    docs = read_packs(tmp_path)
    assert [doc['pack']['id'] for doc in docs] == ['demo.base', 'demo.label', 'demo.consumer']
    expected = Blueprint('demo.label').require('demo.base').component(
        'Label', target='node', requires=['demo.base.Flag'], fields={'name': field('str', default='样例')})
    assert compile_blueprint(docs) == compile_blueprint([docs[0], expected, consumer])


def test_cli_export_and_check_with_transitive_dependencies(tmp_path):
    base = write(tmp_path / 'base.yaml', BASE)
    label = write(tmp_path / '标签.mw', LABEL)
    item = write(tmp_path / 'item.mw', 'pack demo.item @1\nuse demo.label @1\n')
    exported = cli(label)
    assert exported.returncode == 0, exported.stderr
    doc = json.loads(exported.stdout)
    assert doc['format'] == 'meanwhile.blueprint/2'
    assert doc['components']['Label']['fields']['name']['default'] == '样例'
    for dependency in (label, write(tmp_path / 'label.json', exported.stdout)):
        checked = cli(item, '--check', '--dep', base, '--dep', dependency)
        assert checked.returncode == 0, checked.stderr
        assert not checked.stdout


def test_cli_check_requires_declared_dependencies(tmp_path):
    label = write(tmp_path / 'label.mw', LABEL)
    result = cli('--check', label)
    assert result.returncode != 0 and not result.stdout
    assert 'demo.base' in result.stderr and 'Traceback' not in result.stderr


def test_cli_inspect_keeps_positional_calls_and_marks_dynamic_targets(tmp_path):
    path = write(tmp_path / 'jobs.mw', '''pack demo.jobs @1
enum State { 'open', 'done' }
component Job on node { state: State }
fn eligible(points: int, cost: int) -> bool { return points >= cost }
action Finish(job: node, points: int) requires write {
    guard job:Job.state == 'open' and eligible(points, 3)
    set job:Job.state = 'done'
}
action Reset(job: node, retry: bool) requires write {
    set job:Job.state = match { retry => 'open', _ => 'done' }
}
''')
    result = cli('inspect', path, '--field', 'Job.state')
    assert result.returncode == 0, result.stderr
    facts = json.loads(result.stdout)
    finish, reset = facts['entries']
    assert 'eligible(points, 3)' in finish['guards'][0]['expr']
    assert reset['writes'][0]['statement']['value'] == 'choose(retry, "open", "done")'
    edge, = facts['transitions']
    assert (edge['action'], edge['from'], edge['to']) == ('Finish', 'open', 'done')
    unknown, = facts['unresolved']
    assert (unknown['name'], unknown['reason']) == ('Reset', 'dynamic_target')


def test_mw_syntax_errors_include_source_path(tmp_path):
    path = write(tmp_path / 'demo/bad/blueprint.mw', 'pack demo.bad @1\ncomponent {')
    with pytest.raises(ValueError) as error:
        read_packs(tmp_path)
    assert str(path) in str(error.value)
    result = cli(path)
    assert result.returncode != 0 and not result.stdout
    assert str(path) in result.stderr and 'Traceback' not in result.stderr
