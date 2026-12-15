"""Run with PYTHONPATH=engine engine/.venv/bin/python examples/magic_views.py."""

from view_sdk import Module, field


magic = Module('magic_ui', '1.0.0', requires_types={'magic': '1.0.0'})
bar = magic.renderer('ManaBar', accepts='magic.Mana', base='ui.Progress', filled='◆', empty='◇')
magic.widget('CasterStatus', children=[field('magic.Caster.mana', renderer=bar)])
magic.block('Incantation', 'italic')

if __name__ == '__main__':
    import json
    print(json.dumps({
        'format': 'meanwhile.package/2', 'package_id': '3e0e81fb-acb8-513c-bb6b-18a82d89ae82',
        'id': 'magic_ui', 'version': '1.0.0', 'requires': {'narrative': '1.0.0', 'magic': '1.0.0'},
        'dependency_ids': {
            'narrative': 'ed34749b-10b2-5235-a3de-e3ac8c7cd700',
            'magic': 'd328adee-9c98-585f-b5b1-210135f71925',
        },
        'resources': [{
            'id': 'magic_ui.Views', 'resource_id': '83da3b08-e866-502d-ba8f-602ffa11e210',
            'resource_version': '1.0.0', 'type': 'narrative.Views',
            'metadata': {'name': 'magic_ui'}, 'data': magic.compile(),
        }],
    }, ensure_ascii=False, indent=2))
