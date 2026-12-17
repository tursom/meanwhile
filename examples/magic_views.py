"""Run .venv/bin/python examples/magic_views.py to emit the v2 view package.

The host renders the bar and italic text from projected data. Use the same
owner-only read grants as magic_types for the caster's scope.
"""
import json

from meanwhile.contracts.packaging import PACKAGE_FORMAT, parse_manifest, serialize
from meanwhile.sdk import Blueprint, statement

if __package__:
    from . import magic_types
else:
    import magic_types


magic = Blueprint('magic_ui', 2).require('magic', 2)
magic.view('CasterStatus', params={'caster': 'ref(node)'}, body=[
    statement('project', where='has(caster, magic.Caster)', fields={
        'mana': 'get(caster, magic.Caster.mana)', 'capacity': '120', 'filled': "'◆'", 'empty': "'◇'"}),
])
magic.view('Incantation', params={'text': 'str'}, body=[
    statement('project', fields={'text': 'text', 'style': "'italic'"}),
])


def package():
    magic.compile(magic_types.magic)
    return parse_manifest(serialize({
        'format': PACKAGE_FORMAT, 'package_id': '3e0e81fb-acb8-513c-bb6b-18a82d89ae82',
        'id': 'magic_ui', 'version': '2.0.0', 'requires': {'magic': '2.0.0'},
        'dependency_ids': {'magic': magic_types.PACKAGE_ID}, 'resources': [{
            'id': 'magic_ui.Blueprint', 'resource_id': '83da3b08-e866-502d-ba8f-602ffa11e210',
            'resource_version': '2.0.0', 'type': 'core.Blueprint', 'data': magic.document(),
        }],
    }))


if __name__ == '__main__':
    print(json.dumps(package(), ensure_ascii=False, indent=2))
