"""Inspect trusted Story templates with synthetic fixtures, no server or account."""

import argparse
import json
from pathlib import Path
import sys


ENGINE = Path(__file__).resolve().parents[1] / 'engine'
sys.path.insert(0, str(ENGINE))
from guidance.story.adapter import catalog, request
from guidance.story.plan import context_plan, help_plan
from prompts import Catalog, PromptError, render


FIXTURES = ('ordinary_full', 'ordinary_delta', 'give_same_room', 'give_remote')


def fixture(name):
    actor = {'capabilities': ['spatial.Located', 'inventory.Carrier'], 'spatial': {'scene': 'shop'},
             'inventory': ['book']}
    if name == 'give_remote':
        actor = {'capabilities': ['perception.Network']}
    state = {'controlled_id': 'traveler', 'characters': {'traveler': actor}}
    if name.startswith('give_'):
        return help_plan(state, 'give')
    return context_plan(state, mode=name.removeprefix('ordinary_'), metadata={}, flags={'resources'})


def inspect(args):
    source = catalog()
    if args.command in ('list', 'show'):
        local = Catalog.load(ENGINE / 'guidance' / 'story' / 'local', {})
        rows = []
        for templates in (source.templates, local.templates):
            for (topic, audience, variant), template in sorted(templates.items()):
                row = dict(id=topic, audience=audience, variant=variant, version=template.version)
                if args.command == 'show':
                    if topic != args.topic or (args.variant and args.variant != variant):
                        continue
                    row.update(slots=template.slots, text=template.text)
                rows.append(row)
        if not rows:
            raise ValueError('没有匹配的模板或变体')
        return rows

    plan = fixture(args.fixture)
    req = request(plan)
    if args.command == 'preview':
        if args.topic:
            req['blocks'] = [b for b in req['blocks'] if b['id'] == args.topic]
            if not req['blocks']:
                raise ValueError('该样例没有选择这个主题；用 explain 查看选择结果')
        if args.variant:
            for block in req['blocks']:
                block['variants'] = [args.variant]
        return render(source, req)

    result = render(source, req, explain=True)
    topics = {b['key']: b['id'] for b in req['blocks']}
    trace = [dict(row, topic=topics[row['key']]) for row in result['trace']]
    info = dict(fixture=args.fixture, catalog=source.digest, teaching_chars=sum(r['chars'] for r in trace),
                budget_chars=plan.budget, over_budget=result['over_budget'], blocks=trace)
    if args.command == 'explain':
        info.update(stage=plan.stage, topic=plan.topic, constraints=plan.constraints, status=plan.status,
                    next=plan.op, requires=plan.requires)
    return info


def main():
    parser = argparse.ArgumentParser(prog='story prompts', description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('list')
    show = commands.add_parser('show')
    show.add_argument('topic')
    show.add_argument('--variant')
    for op in ('preview', 'explain', 'stats'):
        sub = commands.add_parser(op)
        sub.add_argument('--fixture', choices=FIXTURES, required=True)
        if op == 'preview':
            sub.add_argument('topic', nargs='?')
            sub.add_argument('--variant')
    args = parser.parse_args()
    try:
        print(json.dumps(inspect(args), ensure_ascii=False, indent=2))
    except (ValueError, PromptError) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    main()
