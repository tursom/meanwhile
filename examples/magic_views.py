"""Run with PYTHONPATH=engine engine/.venv/bin/python examples/magic_views.py."""

from view_sdk import Module, field


magic = Module('magic_ui', '1.0.0', requires_types={'magic': '1.0.0'})
bar = magic.renderer('ManaBar', accepts='magic.Mana', base='ui.Progress', filled='◆', empty='◇')
magic.widget('CasterStatus', children=[field('magic.Caster.mana', renderer=bar)])
magic.block('Incantation', 'italic')

if __name__ == '__main__':
    import json
    print(json.dumps({'id': 'magic_ui', 'version': '1.0.0', 'requires': {'magic': '1.0.0', 'narrative': '1.0.0'},
                      'resources': [{'id': 'magic_ui.Views', 'type': 'narrative.Views', 'data': magic.compile()}]},
                     ensure_ascii=False, indent=2))
