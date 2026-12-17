"""Run .venv/bin/python examples/magic_types.py to emit a compiled v2 package.

Keep Caster and Channel in owner-readable scopes. V2 enforces read grants on
scopes and fields. A label such as 'self' on a property grants no protection.
"""
import json

from meanwhile.contracts.packaging import PACKAGE_FORMAT, parse_manifest, serialize
from meanwhile.sdk import Blueprint, field, statement


magic = Blueprint('magic', 2)
magic.component('Caster', target='node', fields={'mana': field('int', min=0, max=120)})
magic.component('Crystal', target='node', fields={'energy': field('int', min=0, max=500)})
magic.component('Channel', target='edge', fields={'rate': field('int')})
magic.action('InitCaster', required_perm='author', params={'caster': 'ref(node)', 'mana': 'int'},
             guards=['not has(caster, Caster)', 'mana >= 0 and mana <= 120'],
             body=[statement('patch', target='caster', component='Caster', fields={'mana': 'mana'})])

PACKAGE_ID = 'd328adee-9c98-585f-b5b1-210135f71925'


def package():
    magic.compile()
    return parse_manifest(serialize({
        'format': PACKAGE_FORMAT, 'package_id': PACKAGE_ID, 'id': 'magic', 'version': '2.0.0',
        'requires': {}, 'resources': [{
            'id': 'magic.Blueprint', 'resource_id': '70bb7326-3c10-549c-9831-737355deefa0',
            'resource_version': '2.0.0', 'type': 'core.Blueprint', 'data': magic.document(),
        }],
    }))


if __name__ == '__main__':
    print(json.dumps(package(), ensure_ascii=False, indent=2))
