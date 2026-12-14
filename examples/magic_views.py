"""Run with PYTHONPATH=engine engine/.venv/bin/python examples/magic_views.py."""

from view_sdk import Module, field


magic = Module('magic_ui', '1.0.0', requires_types={'magic': '1.0.0'})
bar = magic.renderer('ManaBar', accepts='magic.Mana', base='ui.Progress', filled='◆', empty='◇')
magic.widget('CasterStatus', children=[field('magic.Caster.mana', renderer=bar)])
magic.block('Incantation', 'italic')

if __name__ == '__main__':
    magic.compile('views/magic_ui.ir.json')
