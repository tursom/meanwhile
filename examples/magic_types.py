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
    print(json.dumps({'id': 'magic', 'version': '1.0.0', 'resources': [
        {'id': 'magic.Types', 'type': 'core.TypePackage', 'data': magic.compile()}]}, ensure_ascii=False, indent=2))
