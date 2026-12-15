"""Run with PYTHONPATH=engine engine/.venv/bin/python examples/magic_types.py."""

from type_system.sdk import Module


magic = Module('magic', '1.0.0')
mana = magic.define('Mana', 'std.Resource', capacity=120)
charge = magic.define('Charge', 'core.Integer', min=0, max=500)
reserve = magic.property('reserve', mana, '魔力', audience='self', importance='high')
energy = magic.property('energy', charge, '能量', audience='observable')
rate = magic.property('rate', 'core.Integer', '速率', audience='source', unit='点/分')
magic.component('Caster', mana=reserve)
crystal = magic.node('Crystal', energy=energy)
magic.edge('Channel', 'core.Character', crystal, properties={'rate': rate})

if __name__ == '__main__':
    import json
    print(json.dumps({
        'format': 'meanwhile.package/2', 'package_id': 'd328adee-9c98-585f-b5b1-210135f71925',
        'id': 'magic', 'version': '1.0.0', 'requires': {},
        'resources': [{
            'id': 'magic.Types', 'resource_id': '70bb7326-3c10-549c-9831-737355deefa0',
            'resource_version': '1.0.0', 'type': 'core.TypePackage',
            'metadata': {'name': 'magic'}, 'data': magic.compile(),
        }],
    }, ensure_ascii=False, indent=2))
