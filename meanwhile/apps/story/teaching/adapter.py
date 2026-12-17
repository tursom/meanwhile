"""Story decisions stay here; the copy renderer never sees a save or a report."""

from dataclasses import dataclass, field
from functools import lru_cache
from meanwhile.contracts.guidance.story import ROOT
from meanwhile.contracts.prompts import Catalog, PromptError, render


@dataclass(frozen=True)
class GuidePlan:
    stage: str
    topic: str
    status: str = 'read_only'
    op: str = 'stop'
    requires: tuple = ()
    more: tuple = ()
    evidence: tuple = ()
    constraints: tuple = ()
    args: dict = field(default_factory=dict)
    variant: str = 'normal'
    budget: int = 450


SLOTS = {
    'narration.control': {'actor_id': str},
    'interaction.give': {'actor_id': str},
    'interaction.move': {'actor_id': str},
    'interaction.pay': {'actor_id': str},
    'onboarding.topics': {'topics': str},
    'onboarding.turn': {'topics': str},
    'simulation.requests': {'jobs': int},
    'simulation.breakpoint': {'end': int},
    'building.source_match': {'sources': int},
    'recovery.interrupted': {'end': int},
    'recovery.domain_interrupt': {'end': int},
}


@lru_cache(maxsize=1)
def catalog():
    source = Catalog.load(ROOT / 'templates', SLOTS)
    for topic, audience, variant in source.templates:
        base = 'recovery' if topic.startswith('recovery.') else 'normal'
        if (audience != 'narrator' or (topic, audience, base) not in source.templates
                or variant not in (base, 'brief', 'tutorial', 'reference')):
            raise ValueError('invalid story template family')
    return source


def request(plan):
    blocks = []
    for i, topic in enumerate((plan.topic, *plan.constraints)):
        if topic.startswith('recovery.'):
            variants = ['recovery']
        elif plan.variant == 'normal':
            variants = ['normal']
        else:
            variants = [plan.variant, 'normal']
            if plan.variant == 'tutorial' and topic == 'simulation.resources':
                variants.append('brief')
        blocks.append(dict(key=f'b{i}', id=topic, variants=variants, required=True,
                           args={name: plan.args[name] for name in SLOTS.get(topic, {})}))
    return dict(audience='narrator', budget_chars=plan.budget, blocks=blocks)


def _copy(plan):
    req = request(plan)
    source = catalog()
    blocks = render(source, req)['blocks']
    if len(blocks) != len(req['blocks']):
        raise ValueError('missing required block')
    result = []
    for expected, block in zip(req['blocks'], blocks):
        topic, variant = expected['id'], block['variant']
        template = source.templates[topic, 'narrator', variant]
        if (expected['key'] != block['key'] or topic != block['id'] or variant not in expected['variants']
                or block['version'] != template.version or not isinstance(block['text'], str) or not block['text'].strip()):
            raise ValueError('invalid required block')
        result.append(dict(code=topic, text=block['text'], template=dict(id=topic, variant=variant,
                                                                       version=template.version)))
    return result


def guide(plan):
    result = dict(format='guide/1', stage=plan.stage, status=plan.status, topic=plan.topic,
                  evidence=[list(path) for path in plan.evidence], more=list(plan.more),
                  next=dict(op=plan.op, requires=list(plan.requires)))
    try:
        decision, *constraints = _copy(plan)
    except (PromptError, ValueError, KeyError, TypeError, OSError, AttributeError):
        # An incomplete explanation cannot accompany any actionable suggestion.
        result.update(next=dict(op='stop', requires=list(plan.requires)), more=[], constraints=[],
                      template=dict(id='recovery.fallback', variant='recovery', version=1),
                      decision='主持提示不完整。保留原结果和所有待决事项，只读核对同一目标与完整现场；不要写入或代选。')
    else:
        result.update(decision=decision['text'], template=decision['template'], constraints=constraints)
    return result
