"""Single-writer, in-memory domain reducer for a trusted host.

Bind a verified artifact and its trusted symbol report. All inputs other than
Worker proposals are host facts/actions, not a model-facing command language.
Only view() is a subject projection. Payloads are private pre-delivery records;
the execution layer owns opaque aliases, task barriers and durable publication.
"""

from copy import copy, deepcopy
from functools import wraps

from compiler_v8 import canonical, verify
from runtime_v8 import metrics, transforms
from runtime_v8.propagation import propagate
from runtime_v8.reducers import reduce_values
from runtime_v8.tasks import subject_view

from . import perception
from .cognition import (ENCODING, IDENTITY, INTERPRETATION, RECONSTRUCTION, RULES,
                        confidence, reducer, require, text)
from .retention import Retention


def _change(method):
    @wraps(method)
    def apply(self, *args, preview=False, **kwargs):
        self._check(write=True)
        draft = copy(self)
        draft._data = deepcopy(self._data)
        result = method(draft, *args, **kwargs)
        canonical.canonical_bytes(draft._data)
        self._check(write=True)
        if not preview:
            self._data = draft._data
        return deepcopy(result)
    return apply


def _payload(stimuli, priors):
    return deepcopy(dict(stimuli=[dict(s, alias=f's{i}') for i, s in enumerate(stimuli)],
                         active_priors=[dict(p, alias=f'p{i}') for i, p in enumerate(priors)]))


def _local_claims(proposal, payload, contract):
    """Resolve transient aliases/labels now. Never turn them into graph keys."""
    claims = reducer(proposal, payload, contract)['claims']
    evidence = {s['alias']: s['type'] for s in payload['stimuli'] + payload['active_priors'] if 'type' in s}
    kinds = {c['label']: c['kind'] for c in claims}
    for claim in claims:
        del claim['label']
        if 'premises' in claim:
            claim['premises'] = [kinds[p] for p in claim['premises']]
        else:
            claim['evidence'] = [evidence[a] for a in claim['evidence']]
    return claims


class Mind:
    def __init__(self, ir, report, owner, authority, *, gains, held=0, records=(), audit=None):
        self._authority = authority
        self._audit = audit
        self._ir = verify(ir, authority().trust)
        self._binding = deepcopy(report['instances'][owner])
        self._bp = self._ir['scope_blueprints'][self._binding['blueprint']]
        topology = self._ir['meta_topology']
        sid = self._binding['scope']
        scope, = [s for s in topology['scopes'] if s['id'] == sid]
        require(scope['blueprint'] == self._binding['blueprint'])
        self._scope = dict(id=sid, gen=scope['gen'])
        self._route, = [r for r in topology['routes'] if r['target'] == sid]
        source, = [s for s in topology['scopes'] if s['id'] == self._route['source']]
        world = self._ir['scope_blueprints'][source['blueprint']]
        self._projection, = [p for p in world['projections'] if p['id'] == self._route['projection']]
        self._gains = gains.copy()
        self._clock = Retention(self._bp, self._binding, self._scope)
        self._contracts = {ref: t for ref, key in report['contracts'].items()
                           for t in self._bp['semantic_tasks'] if t['contract_ref'] == key}
        self._check()
        fields = {x['id']: x['value'] for x in self._bp['initial']}
        initial = {k: fields[v] for k, v in self._binding['slots'].items() if v in fields}
        priors = []
        if 'prior' in initial:
            priors.append(dict(belief=initial['prior']))
        if 'familiar_name' in initial:
            priors.append({k: initial['familiar_' + k] for k in ('name', 'role', 'impression')})
        self._data = dict(metrics=metrics.initialize(self._bp), priors=priors, held=held,
                          records=[dict(type='issue_record', name=text(name), serial=serial)
                                   for serial, name in records],
                          windows=[], current=[], frame=0, episodes={}, vigilance={}, cues=[], next_id=0,
                          speech={}, assertions=[], conflicts=[], actions={}, models={})

    def _check(self, *, write=False, route=False):
        access = self._authority()
        verify(self._ir, access.trust)
        key = self._scope['id'], self._scope['gen']
        if key not in access.read or (write and key not in access.write):
            raise PermissionError('private mind')
        if route and (self._route['out_grant'], self._route['in_grant']) not in access.routes:
            raise PermissionError('inactive projection')

    def _task(self, ref, payload):
        self._check()
        task = self._contracts.get(ref)
        if not task or task['execution'] != 'isolated':
            raise PermissionError('isolated judgment unavailable')
        require(len(canonical.canonical_bytes(payload)) <= task['limits']['max_bytes'])
        return payload

    def fork(self):
        """Detached domain branch, not a transport lease or a grant."""
        self._check()
        other = copy(self)
        other._data = deepcopy(self._data)
        return other

    def _new_id(self):
        self._data['next_id'] += 1
        return f"n{self._data['next_id']}"

    def _new_episode(self, summary, impression, **extra):
        key = self._new_id()
        selection = dict(summary=summary, edge=impression)
        self._data['episodes'][key] = dict(gen=1, form='vivid', selection=selection,
            core=self._clock.channel(self._data['metrics'], 'core'), **extra)
        return key

    def view(self):
        self._check()
        d = self._data
        episodes = {}
        for key, e in d['episodes'].items():
            episodes[key] = dict(form=e['form'], retention=self._clock.effective(d['metrics'], e['core']),
                                 **e['selection'])
            for name in ('identities', 'reinterpretations', 'report'):
                if name in e:
                    episodes[key][name] = e[name]
        speech = {k: {n: v['value'] for n, v in channels.items()} for k, channels in d['speech'].items()}
        return subject_view(dict(episodes=episodes, speech=speech, current=d['current'],
                                 **{k: d[k] for k in ('priors', 'assertions', 'conflicts', 'models')}))

    def inspect(self):
        """Host diagnostics only. The caller must also hold separate audit access."""
        self._check()
        if not self._audit or (self._scope['id'], self._scope['gen']) not in self._audit():
            raise PermissionError('audit denied')
        return deepcopy(self._data)

    @_change
    def sample(self, events, *, instrument=False):
        self._check(route=True)
        d = self._data
        require(type(events) is list and type(instrument) is bool)
        require(all((RULES['senses']['signals'][e['signal']]['channel'] == 'instrument') == instrument
                    for e in events if e.get('reachable', True)))
        # Instrument readings use only the already allocated sustained focus.
        capacity = d['metrics']['current'][self._binding['metrics']['bandwidth']]
        held = capacity - d['held'] if instrument else d['held']
        window = perception.sample(self._bp, self._binding, self._route, self._projection,
                                   d['metrics'], events, self._gains, held)
        if not instrument:
            d['held'] = window['held']
        accepted = ([window['focus']] if window['focus'] else []) + window['samples']
        d['frame'] += 1
        d['current'] = [r['features'] for r in accepted]
        d['windows'] = [*d['windows'][-3:], dict(stimuli=d['current'], tasks=window['tasks'])]
        self._check(route=True)
        return window

    def encoding_payload(self):
        self._check()
        windows = self._data['windows']
        task = self._contracts.get(ENCODING)
        if not task or not any(task['id'] in w['tasks'] for w in windows):
            return None
        # The salient stimulus leads, then the earlier buffer and orienting frame.
        stimuli = [s for w in sorted(windows, key=lambda w: not w['tasks']) for s in w['stimuli']
                   if s['type'] not in ('pressure_reading', 'clock_reading', 'serial_reading')]
        return self._task(ENCODING, _payload(stimuli, self._data['priors']))

    @_change
    def encode(self, proposal):
        payload = self.encoding_payload()
        require(payload is not None)
        claims = _local_claims(proposal, payload, ENCODING)
        specs = RULES['contracts'][ENCODING]
        d = self._data
        summary = '；'.join(specs[c['kind']]['gist'] for c in claims)
        kinds = {k for c in claims for k in c.get('evidence', [])}
        key = self._new_episode(summary, dict(familiar=True))
        e = d['episodes'][key]
        details = dict(claims=claims, sequence=[s['type'] for w in d['windows'] for s in w['stimuli']])
        for w in d['windows']:
            for s in w['stimuli']:
                for field in ('reading', 'second'):
                    if field in s:
                        details[field] = s[field]
        e['detail'] = self._clock.channel(d['metrics'], 'detail')
        e['selection']['details'] = details
        for claim in claims:
            role = specs[claim['kind']].get('shadow')
            if role:
                shadow = self._new_id()
                claim['subject'] = shadow
                e['identities'] = dict(original=shadow, current=shadow, links=[],
                                       nodes={shadow: dict(role=role, status='active')})
        for seed in sorted(kinds):
            self._cue(seed, key, 'none', 10000)
            if seed in RULES['activation']['triggers']:
                d['vigilance'][seed] = self._clock.channel(d['metrics'], 'vigilance')
        d['windows'] = []
        return key

    @_change
    def report(self, key, name, description, surprise):
        self._check(route=True)
        e = self._data['episodes'][key]
        require('identities' in e and type(surprise) is int and 0 <= surprise <= 100)
        e['report'] = dict(type='clothing_report', name=text(name), description=text(description),
                           epistemic_source='reported', perceived_source='reported')
        e['review'] = surprise >= RULES['review_threshold']
        return e['review']

    def identity_payload(self, key):
        self._check()
        d = self._data
        e = d['episodes'][key]
        if not e.get('review') or 'identities' not in e:
            return None
        stimuli = [dict(type='anonymous_figure'), subject_view(e['report'])]
        priors = []
        for item in d['current']:
            if item['type'] == 'serial_reading' and item.get('serial'):
                stimuli.append(item)
                priors.extend(p for p in d['records'] if p['serial'] == item['serial'])
        return self._task(IDENTITY, _payload(stimuli, priors))

    @_change
    def identify(self, key, at, proposal):
        payload = self.identity_payload(key)
        require(payload is not None)
        claim, = _local_claims(proposal, payload, IDENTITY)
        e = self._data['episodes'][key]
        ids = e['identities']
        name = e['report']['name']
        require(ids['current'] == ids['original'])
        ids.setdefault('assessments', []).append(dict(claim, name=name, at=text(at)))
        if (claim['kind'] != 'linked_identity' or claim['certainty'] < RULES['merge_threshold']
                or {p['name'] for p in payload['active_priors']} != {name}):
            return False
        plan = self._clock.transforms[self._binding['transforms']['identify']]
        require(plan['policy']['mode'] == 'history_preserving_supersede')
        old, new = ids['original'], self._new_id()
        ids['nodes'][old]['status'] = 'superseded'
        ids['nodes'][new] = dict(name=name, status='active')
        ids['links'].append(dict(claim, type='IdentifiedAs', source=old, target=new, discovered_at=at))
        ids['current'] = new
        e['selection']['summary'] += '；后来推断是' + name
        return True

    @_change
    def split(self, key, previous, reason):
        ids = self._data['episodes'][key]['identities']
        require(previous == ids['current'] and previous != ids['original'])
        new = self._new_id()
        ids['nodes'][new] = dict(role='hypothesis', status='active')
        ids['links'].append(dict(type='Contradicts', source=new, target=previous, reason=text(reason)))
        ids['current'] = new  # Redirect only this interpretation, never the original subject.
        self._data['episodes'][key]['selection']['summary'] += '；该身份判断已被质疑'
        return new

    @_change
    def relearn(self, account):
        self._check(route=True)
        return self._new_episode(text(account), dict(perceived_source='reported', epistemic_source='reported'))

    def _cue(self, stimulus, key, protection, weight):
        require(key in self._data['episodes'] and protection in ('none', 'keep_dormant', 'keep_alive'))
        require(type(weight) is int and 0 < weight <= 10000)
        self._data['cues'].append(dict(seed=stimulus, target=key, protection=protection, weight=weight))

    @_change
    def associate(self, stimulus, key, *, protection='none', weight=10000):
        require(stimulus in {s['type'] for s in self._data['current']})
        self._cue(stimulus, key, protection, weight)

    @_change
    def detach(self, stimulus, key):
        self._data['cues'] = [c for c in self._data['cues'] if (c['seed'], c['target']) != (stimulus, key)]
        return self._advance(0)

    def candidates(self):
        """Host-only handles, scoped to a local evidence frame, not Worker aliases."""
        self._check()
        d = self._data
        config = RULES['activation']
        seeds = {s['type']: 10000 for s in d['current']}
        if not seeds:
            return []
        edges, nodes = [], set(seeds)
        def arc(kind, start, end, weight):
            nodes.add(end)
            edges.append(dict(id=f'e{len(edges)}', gen=1, type=kind, attrs=dict(weight=weight),
                              source=dict(id=start, gen=1), target=dict(id=end, gen=1)))
        proxies = {}
        for cue in d['cues']:
            if cue['seed'] in seeds:
                seed = cue['seed']
                if seed not in proxies:
                    proxies[seed] = 'proxy_' + seed
                    arc('Cues', seed, proxies[seed], 10000)
                arc('Cues', proxies[seed], cue['target'], cue['weight'])
        for seed in sorted(seeds.keys() & d['vigilance'].keys()):
            strength = self._clock.effective(d['metrics'], d['vigilance'][seed])
            arc('Triggers', seed, 'vigilance', config['vigilance'] * strength // 100)
        graph = dict(scope=self._scope, edges=edges,
                     nodes=[dict(id=n, gen=1, type='Local', attrs={}) for n in sorted(nodes)])
        spec = dict(transfer=dict(scale=10000, cycle_policy='simple_path', noise_floor=1),
                    edge_filter=dict(allowed_types=['Cues', 'Triggers']),
                    frontier=dict(max_hops=config['depth'], max_visited_nodes=config['nodes'], max_bytes=config['bytes']))
        values = propagate(graph, seeds, spec)['values']
        ordered = sorted(values.keys() - seeds.keys() - set(proxies.values()), key=lambda k: (-values[k], k))
        return [dict(id=k, gen=1, score=values[k], scope=self._scope.copy(), frame=d['frame'])
                for k in ordered[:config['results']]]

    def recall_payload(self, candidate):
        require(candidate in self.candidates())
        e = self._data['episodes'].get(candidate['id'])
        require(e is not None and candidate['gen'] == e['gen'])
        if e['form'] != 'gist':
            return None
        return self._task(RECONSTRUCTION, _payload([dict(type='gist', text=e['selection']['summary'])],
                                                   self._data['priors']))

    @_change
    def recall(self, candidate, action, *, proposal=None):
        self._check()
        key = candidate['id']
        d = self._data
        previous = d['actions'].get(text(action))
        if previous:
            require(previous == key)
            return False
        require(candidate in self.candidates() and key in d['episodes'])
        e = d['episodes'][key]
        require(e['gen'] == candidate['gen'])
        if proposal is not None:
            payload = self.recall_payload(candidate)
            require(payload is not None)
            claim, = _local_claims(proposal, payload, RECONSTRUCTION)
            e.setdefault('reinterpretations', []).append(dict(claim, type='Reinterprets', target=key))
        if e['form'] != 'dormant':
            self._clock.strengthen(d['metrics'], e['core'])
        d['actions'][action] = key
        return True

    @_change
    def rehearse(self, key, action):
        d = self._data
        if text(action) in d['actions']:
            require(d['actions'][action] == key)
            return False
        self._clock.strengthen(d['metrics'], d['episodes'][key]['core'])
        d['actions'][action] = key
        return True

    @_change
    def advance(self, delta):
        return self._advance(delta)

    def _advance(self, delta):
        d = self._data
        start = deepcopy(d['metrics'])
        metrics.advance(self._bp, d['metrics'], {}, self._clock.axis, delta)
        if delta:
            d['current'], d['windows'] = [], []
        changes = []
        for key, e in list(d['episodes'].items()):
            protections = {c['protection'] for c in d['cues'] if c['target'] == key}
            for tick, form in self._clock.settle(start, d['metrics'], e, protections):
                changes.append((tick, key, form))
            if e['form'] != 'vivid':
                e.pop('report', None)
                e.pop('review', None)
                if 'identities' in e:
                    e['identities'].pop('assessments', None)
            if e['form'] == 'evictable':
                del d['episodes'][key]
                d['cues'] = [c for c in d['cues'] if c['target'] != key]
        for key, channels in list(d['speech'].items()):
            for name, channel in list(channels.items()):
                if not self._clock.effective(d['metrics'], channel['anchor']):
                    del channels[name]
            if not channels:
                del d['speech'][key]
        d['vigilance'] = {k: a for k, a in d['vigilance'].items() if self._clock.effective(d['metrics'], a)}
        return sorted(changes, key=lambda row: row[:2])

    @_change
    def observe(self, speaker, *, words=None, movement=None, understands=True, strength=None):
        """Encode only the delivered words and/or observed parts of a Move."""
        self._check(route=True)
        strength = strength or {}
        channels = {}

        def add(name, value):
            anchor = self._clock.channel(self._data['metrics'], name, base=strength.get(name))
            channels[name] = dict(anchor=anchor, value=value)

        if movement is not None and self._gains.get('visual'):
            require('object' in movement and movement.keys() <= {'object', 'destination'})
            add('observed_fact', dict(actor=text(speaker), certainty=9600,
                                      **{k: text(v) for k, v in movement.items()}))
        if words is not None and self._gains.get('audio'):
            add('verbatim', dict(text=text(words), certainty=9000))
            cues = [tag for word, tag in RULES['lexicon'].items() if understands and word in words]
            add('anchor', dict(speaker=text(speaker), status='uninterpreted', cues=cues))
        if channels:
            key = self._new_id()
            self._data['speech'][key] = channels
            return key

    def interpretation_payload(self, key):
        self._check()
        channels = self._data['speech'].get(key, {})
        stimuli = [dict(type=k, **channels[k]['value']) for k in ('verbatim', 'anchor') if k in channels]
        if stimuli and 'interpretation' not in channels:
            return self._task(INTERPRETATION, _payload(stimuli, self._data['priors']))

    @_change
    def interpret(self, key, proposal):
        payload = self.interpretation_payload(key)
        require(payload is not None)
        claim, = _local_claims(proposal, payload, INTERPRETATION)
        state = self._data['metrics']
        self._data['speech'][key]['interpretation'] = dict(anchor=self._clock.channel(state, 'core'),
                                                         value=dict(claim, at=self._clock.tick(state)))

    @_change
    def model(self, proxy, belief):
        # A local proposition, deliberately no lookup of another scope by name.
        self._data['models'][text(proxy)] = text(belief)

    @_change
    def assert_fact(self, subject, relation, target, start, end, certainty, evidence,
                    *, relevant=False, resolved=False):
        d = self._data
        claim = dict(id=self._new_id(), source=[text(subject), text(relation)], target=text(target),
                     certainty=confidence(certainty), evidence=text(evidence),
                     valid_span=dict(metric=self._clock.axis, start=start, end=end))
        transform = self._clock.transforms[self._binding['transforms']['compare']]
        merged = transforms.apply(transform, {'assertions': d['assertions'] + [claim]}, scope=self._scope)
        scores = {a['id']: a['certainty'] for a in merged['assertions']}
        surprise = 0
        for edge in merged['conflicts']:
            if claim['id'] in edge['pair']:
                surprise = max(surprise, min(scores[k] for k in edge['pair']) // 100)
        d.update(merged)
        return dict(surprise=surprise, review=relevant and not resolved and surprise >= RULES['conflict_threshold'])

    def belief(self, subject, relation, target, at):
        self._check()
        contributions = []
        for a in self._data['assertions']:
            span = a['valid_span']
            if (a['source'] == [subject, relation] and a['target'] == target and span['start'] <= at
                    and (span['end'] is None or at <= span['end'])):
                contributions.append(dict(group=a['evidence'], value=a['certainty']))
        return reduce_values('noisy_or', contributions, scale=10000)
