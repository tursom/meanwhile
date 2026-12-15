"""Run python examples/rest.py to compile the demo.rest ruleset."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'engine'))

from story_sdk import RuleSet, Character, Event


rules = RuleSet('demo.rest', version='1.0.0', requires={})


@rules.on(Event.TimeElapsed)
def recover(ctx):
    p = ctx.select(Character)
    with ctx.when(p.posture == 'lying'):
        p.prop('body.stamina').increase(ctx.minutes * 2)


if __name__ == '__main__':
    import json
    print(json.dumps({
        'format': 'meanwhile.package/2', 'package_id': '53870ef2-8ac5-5efd-a1c4-507cbe7aea8a',
        'id': 'demo', 'version': '1.0.0', 'requires': {},
        'resources': [{
            'id': 'demo.rest', 'resource_id': '1797964d-a284-55a4-8385-0680c0fdd280',
            'resource_version': '1.0.0', 'type': 'core.RuleSet',
            'metadata': {'name': 'demo.rest'}, 'data': rules.compile(),
        }],
    }, indent=2))
