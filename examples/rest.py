"""Run python examples/rest.py to compile the demo.rest ruleset."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'engine'))

from story_sdk import RuleSet, Character, Scene, Event


rules = RuleSet('demo.rest', version='1.0.0', requires={})


@rules.on(Event.TimeElapsed)
def recover(ctx):
    p = ctx.select(Character)
    room = p.follow('core.LocatedIn', Scene)
    with ctx.when(p.posture == 'lying'):
        p.body.stamina.current.increase(ctx.minutes * 2)


if __name__ == '__main__':
    rules.compile(ROOT / 'rulesets' / 'demo.rest.ir.json')
