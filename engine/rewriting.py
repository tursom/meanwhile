"""Run ordered actions on the turn's private working copy, never on a saved frame."""

from copy import deepcopy

from action_contract import Action, Outcome
import building_actions
import generations


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def _payment(state, action):
    from timers import world_time

    # serde_json turns integers wider than u64 into floats. Mark only these
    # amounts explicitly, preserving exact comparisons before ledger validation.
    def number(value):
        if type(value) is not int:
            return None
        return hex(value) if value.bit_length() > 64 else value

    people, roles, params = state['characters'], action['roles'], action['params']
    if 'amount' in params:
        params = {**params, 'amount': number(params['amount'])}
    wallets = {}
    for ref in roles.values():
        who = ref.removeprefix('character:')
        if who in people:
            person = people[who]
            wallets[who] = {'cash': number(person['cash'])} if 'cash' in person else {}
    result = world_time('payment', roles=roles, params=params, wallets=wallets)
    for effect in result['effects']:
        people[effect['owner'].removeprefix('character:')]['cash'] = effect['after']
    return result


def _dispatch(state, action, *, trace=None):
    from meanwhile_native import rewrite_dispatch
    return rewrite_dispatch(state, action, trace)


def _standard(state, action):
    import domain_actions
    import stdlib
    import type_modules

    name = action['type']
    handlers = stdlib.actions(stdlib.pinned(state['definitions']))
    if name in handlers:
        request = Action.model_validate(action)
        for owner in request.roles.values():
            check(type_modules._exists(state, owner), f'动作主体不存在：{owner}')
        edits = handlers[name](state, request.roles, request.params)
        check(isinstance(edits, dict) and edits, '标准库动作没有生成有效编辑')
        return {'effects': domain_actions.apply_edits(state, edits)}
    raise ValueError(f'未声明变换：{name}')


def protected(state):
    ledger = None
    if state['rewrites']['ledgers']:
        import transforms
        ledger = transforms.protected(state)
    return ledger, building_actions.protected(state)


def validate(state):
    config = state['rewrites']
    building_actions.validate(state)
    if config['transforms'] or config['ledgers'] or config['quantities']:
        import transforms
        import composition
        import spatial_actions
        import domain_actions
        import stdlib
        reserved = {'economy.Pay', *building_actions.actions, *composition.actions, *spatial_actions.actions,
                    *domain_actions.actions, *stdlib.actions(stdlib.pinned(state['definitions']))}
        check(not reserved.intersection(config['transforms']), '不能覆盖内置变换')
        transforms.validate(state)
    scheduled = config['scheduled']
    check(len(set(scheduled)) == len(scheduled) and set(scheduled) <= config['transforms'].keys(), '调度许可无效')
    if config['projections']:
        import action_projection
        action_projection.validate(state)
    if 'speech.Say' in config['transforms']:
        from domains import speech
        speech.validate(state)
    from domains import occurrences
    occurrences.validate(state)
    seen = set()
    for result in state['turn']['outcomes']:
        check(result['id'] not in seen and result['at'] <= state['world']['elapsed_minutes'], '动作结果重复或时间无效')
        seen.add(result['id'])


def _structural_changes(before, graph):
    # Compositions and transfers replace whole records copy-on-write. In-place
    # scalar edits are reported separately by each executor, including equal writes.
    for group, old in before.items():
        current = graph[group]
        for key in old.keys() | current.keys():
            if old.get(key) is not current.get(key):
                yield group[:-1] + ':' + key, '*'


def _manual(request):
    for kind in ('node', 'edge'):
        for key in getattr(request.graph, kind + 's'):
            yield kind + ':' + key, '*'
    for owner, patch in request.graph.property_edits.items():
        for alias in patch:
            yield owner, alias
    for owner, patch in request.components.items():
        if not isinstance(patch, dict):
            raise ValueError('无效组件变更')
        for name, values in patch.items():
            if not isinstance(values, dict):
                yield owner, name
            else:
                for alias in values:
                    yield owner, name + '.' + alias
    for group in ('characters', 'items', 'scenes', 'passages', 'relationships'):
        for key, patch in request.changes.get(group, {}).items():
            for name in patch:
                if group == 'scenes' and name == 'details':
                    for detail in patch[name].root:
                        yield 'scene:' + key, 'details.' + detail
                else:
                    yield group[:-1] + ':' + key, name
    for who in request.routes:
        yield 'character:' + who, 'spatial'


def _identities(state):
    return dict(generations.identities(state))


def _outcome(key, at, action, result, roles, bound):
    receipt = Outcome(id=key, type=result.get('type', action['type']), at=at,
                      roles=roles, generations=bound, params=action['params'],
                      effects=deepcopy(result['effects']), captured=deepcopy(result.get('captured', {})))
    return receipt.model_dump(mode='json')


class _ActionTrace:
    """Private sidecar for one invocation. Never add witnesses to Outcome or the working state."""

    def __init__(self):
        self.result = {}
        self.dependencies = {}
        self.claims = set()

    def structure(self, before, graph, old_generations, generations, changed):
        rows = []
        for owner, _ in sorted(changed):
            kind, key = owner.split(':', 1)
            group = kind + 's'
            row = {'owner': owner}
            if key in before[group]:
                row.update(before=before[group][key], before_generation=old_generations[owner])
            if key in graph[group]:
                row.update(after=graph[group][key], after_generation=generations[owner])
            rows.append(row)
        self.result['structure'] = rows


class Plan:
    def __init__(self, state, request, computed, effects, recorder=None):
        self.state, self.request = state, request
        self.recorder = recorder
        if recorder is not None:
            self._claims = set()
        self.outcomes = state['turn']['outcomes'] = []
        from domains import occurrences, speech
        self.observed_actions = occurrences.enabled(state)
        if speech.enabled(state):
            self.observed_actions.add('speech.Say')
        self.observations = {}
        self.utterances = {}
        self.ids = set()
        self.writes = set()
        self.reads = set()
        self.scheduled = set()
        self.auto = computed.copy()
        for row in effects:
            owner = row['actor']
            self.auto.add((owner if ':' in owner or owner == 'world' else 'character:' + owner, row['field']))
        self.balance = protected(state)

    def guard(self):
        check(self.balance == protected(self.state), '受管存量只能通过守恒转移变更')

    def record(self, action, *, at, key=None):
        from meanwhile_native import rewrite_record
        rewrite_record(self, action, at, key)

    def _observe(self, key, outcome):
        from domains import occurrences, speech
        if outcome['type'] == speech.LOCAL:
            previous = self.outcomes[-2] if len(self.outcomes) > 1 else None
            heard = self.utterances.get(previous['id'], {}) if previous else {}
            speaker = outcome['roles']['actor'].removeprefix('character:')
            audience = self.utterances[key] = speech.observe(self.state, outcome, previous=heard.get(speaker))
            channel = 'speech'
        else:
            audience = occurrences.observe(self.state, outcome)
            channel = 'observation'
        self.observations[key] = audience
        if self.recorder is not None:
            self.recorder.record('dispatch', (channel, key), audience)

    def _witness(self, trace, action, key, at, reads, writes):
        # The event type and timer ID need not identify the original action.
        self._claims.update(trace.claims)
        writes.update(trace.claims)
        trace.result.update(ordinal=len(self.outcomes) - 1, action=action, outcome=self.outcomes[-1],
                            targets={ref: self.state['generations'][ref] for ref, _ in sorted(writes)})
        if trace.claims:
            trace.result['assignments'] = sorted(trace.claims)
        trace.dependencies.update(reads=sorted(reads), writes=sorted(writes))
        self.recorder.record('dispatch', ('action', key), deepcopy(trace.result),
                             dependencies=deepcopy(trace.dependencies))
        if capture := getattr(self.recorder, 'capture', None):
            capture(self.state, 'action', key, at, {'action': action['type'], 'outcome': self.outcomes[-1]})

    def run_action(self, action, due, task_id):
        action = Action.model_validate(action).model_dump()
        check(action['type'] in self.state['rewrites']['scheduled'] and 'actor' not in action['roles'],
              '未获定时执行授权')
        self.guard()
        self.record(action, at=due, key='@timer/' + task_id)

    def finish(self, timer_writes):
        from meanwhile_native import rewrite_finish
        from domains import occurrences
        writes = rewrite_finish(self, timer_writes)
        occurrences.check_sources(self)
        return writes
