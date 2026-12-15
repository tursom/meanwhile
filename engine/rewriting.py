"""Run ordered actions on the turn's private working copy, never on a saved frame."""

from copy import deepcopy

from action_contract import Action, Outcome
import building_actions
import generations


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def _payment(state, action):
    from transforms import transfer_balance

    roles, params = action['roles'], action['params']
    check(roles.keys() == {'actor', 'recipient'} and params.keys() == {'amount', 'reason'}, '支付字段无效')
    payer, payee = roles['actor'], roles['recipient']
    check(payer != payee, '收支双方无效')
    amount = params['amount']
    check(type(amount) is int and amount > 0 and isinstance(params['reason'], str) and params['reason'].strip(),
          '支付需要正整数金额和收支事由')
    wallets = []
    for ref in (payer, payee):
        if ref == 'external':
            wallets.append(None)
            continue
        wallet = state['characters'].get(ref.removeprefix('character:'))
        check(ref.startswith('character:') and wallet is not None, '收支双方无效')
        check('cash' in wallet, '收支双方需要 economy.Wallet')
        wallets.append(wallet)
    before = [w['cash'] if w is not None else None for w in wallets]
    check(before[0] is None or before[0] >= amount, '余额不足')
    after = transfer_balance(*before, amount)
    effects = []
    for owner, wallet, old, new in zip((payer, payee), wallets, before, after, strict=True):
        if wallet is not None:
            wallet['cash'] = new
            effects.append({'owner': owner, 'field': 'cash', 'before': old, 'after': new})
    return {'type': 'economy.Paid', 'effects': effects}


def _dispatch(state, action, *, trace=None):
    name = action['type']
    if name in building_actions.actions:
        return building_actions.execute(state, action)
    if name == 'economy.Pay':
        return _payment(state, action)
    if name in state['rewrites']['transforms']:
        import transforms
        return transforms.execute(state, action, trace=trace)
    import composition
    import spatial_actions
    import domain_actions
    import stdlib
    import type_modules
    if name in composition.actions:
        return {'effects': composition.action(state, action)}
    if name in spatial_actions.actions:
        return {'effects': spatial_actions.execute(state, action, trace=trace)}
    if name in domain_actions.actions:
        return {'effects': domain_actions.execute(state, action)}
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


def _overlaps(a, b):
    return '*' in (a, b) or a == b or a.startswith(b + '.') or b.startswith(a + '.')


def _dependencies(state, action):
    """Track the underlying facts, not the spelling of a graph projection."""
    roles = action['roles']
    spec = state['rewrites']['transforms'].get(action['type'], {})
    if spec:
        check(roles.keys() == spec['roles'].keys(), '变换角色不完整或多余')
    for condition in spec.get('require', ()):
        match = condition['edge']
        kind = match['type']
        source, target = roles[match['source']], roles[match['target']]
        if kind == 'core.Carries':
            yield source, 'inventory'
            yield target, 'location'
        elif kind in ('core.LocatedIn', 'core.Placed'):
            yield source, 'spatial' if source.startswith('character:') else 'location'
        elif kind == 'core.Gaze':
            yield source, 'gaze'
            yield source, 'spatial'
            yield target, 'spatial'
        elif kind == 'core.PartOf':
            yield source, 'parent'
        else:
            for key, edge in state['graph']['edges'].items():
                if (edge['type'], edge['source'], edge['target']) == (kind, source, target):
                    yield 'edge:' + key, '*'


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
        key = key or action['id']
        check(key not in self.ids, f'本轮动作 ID 重复：{key}')
        self.ids.add(key)
        reads = set(_dependencies(self.state, action))
        self.reads.update(reads)
        spec = self.state['rewrites']['transforms'].get(action['type'])
        building = action['type'] in building_actions.actions
        structural = action['type'].startswith('composition.') or (
            spec and any('transfer' in change for change in spec['effects']))
        graph = self.state['graph']
        bound = generations.bind(self.state, action)
        creates = action['type'] in (building_actions.MATERIALIZE, building_actions.PROCESS)
        identities = dict(generations.identities(self.state)) if structural or creates else None
        before = {k: graph[k].copy() for k in ('nodes', 'edges')} if structural else {}
        trace = _ActionTrace() if self.recorder is not None else None
        if trace is not None and structural:
            old_generations = self.state['generations'].copy()
        result = _dispatch(self.state, action, trace=trace)
        roles = action['roles']
        if identities is not None:
            generations.advance(self.state, identities)
            if action['type'] == 'composition.Attach':
                bound['part'] = self.state['generations'][action['roles']['part']]
        if building:
            self.reads.update(result['reads'])
            reads.update(result['reads'])
            if created := result.get('created'):
                role, ref = created
                roles = {**roles, role: ref}
                bound[role] = self.state['generations'][ref]
                result['captured'].update({role: ref, 'generation': bound[role]})
        writes = set(_structural_changes(before, graph))
        if trace is not None and structural:
            trace.structure(before, graph, old_generations, self.state['generations'], writes)
        for effect in result['effects']:
            if 'owner' in effect and 'field' in effect:
                writes.add((effect['owner'], effect['field']))
        (self.scheduled if key.startswith('@timer/') else self.writes).update(writes)
        # A ledger transfer never authorizes a building edit, or vice versa.
        ledger, stock = protected(self.state)
        check(spec or ledger == self.balance[0], '受管存量只能通过守恒转移变更')
        check(building or stock == self.balance[1], '受管物品只能通过构建动作变更')
        self.balance = ledger, stock
        self.outcomes.append(Outcome(id=key, type=result.get('type', action['type']), at=at,
                                     roles=roles, generations=bound, params=action['params'],
                                     effects=deepcopy(result['effects']), captured=deepcopy(result.get('captured', {})))
                             .model_dump(mode='json'))
        if trace is not None:
            # An event type need not identify the transform, and a timer substitutes
            # its own ID for the original action ID. Preserve both identities.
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
        self.guard()
        request, state = self.request, self.state
        now = state['world']['elapsed_minutes']
        allocated = building_actions.reserve(state, request) if building_actions.enabled(state) else None
        if request.actions:
            manual = set(_manual(request))
            for action in request.actions:
                roles = action.roles
                actor = roles.get('actor')
                if actor is not None:
                    check(actor.startswith('character:') and actor[10:] in state['characters'], '无效行动者')
                check(not any((ref, '*') in manual for ref in roles.values()), '动作角色不能同时被整体替换')
                self.record(action.model_dump(), at=now)
        if allocated is not None:
            building_actions.check_manual(state, request, allocated)
        if request.actions or self.scheduled:
            forbidden = self.auto | timer_writes | set(_manual(request))
            for owner, field in sorted(self.writes | self.scheduled | self.reads):
                if any(owner == other and _overlaps(field, name) for other, name in forbidden):
                    raise ValueError(f'动作与本轮写入冲突：{owner}.{field}')
                if (owner, field) in self.writes and (owner, field) in self.scheduled:
                    raise ValueError(f'动作与定时变换冲突：{owner}.{field}')
        for n, payment in enumerate(state['turn']['payments']):
            def ref(person):
                return 'external' if person == 'external' else 'character:' + person
            self.record({'type': 'economy.Pay', 'roles': {'actor': ref(payment['from']),
                                                         'recipient': ref(payment['to'])},
                         'params': {'amount': payment['amount'], 'reason': payment['reason']}},
                        key=f'@payment/{n}', at=now)
        if self.recorder is not None:
            # Commit even the empty prefix: an extra invocation must be observable.
            self.recorder.record('dispatch', 'order', [(row['id'], row['at']) for row in self.outcomes])
            # Do not change ordinary conflict handling. Include semantic overlaps
            # even when spatial settlement reported no diff or payment ran last.
            if self._claims or state['turn']['payments']:
                targets = self._claims | self.writes
                overlaps = {(o, f) for o, f in _manual(request)
                            if any(o == owner and _overlaps(f, field) for owner, field in targets)}
                self.recorder.record('dispatch', 'overrides', sorted(overlaps))
        return self.writes | self.scheduled
