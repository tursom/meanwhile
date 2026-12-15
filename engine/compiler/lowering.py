"""Lower explicit package declarations to the isolated verifier's local slot IR."""

from dataclasses import dataclass

from . import canonical, declarations, errors as err, expressions, schema
from .checker import Bindings, check_route, require, select_tasks
from .expander import expand, _references, MAX_INSTANCES
from .resolver import Resolver, lookup
from .verifier import VERSION, FRAME_BIND_VERSION, FRAME_JOURNAL_VERSION, FRAME_TEXT_VERSION, verify, _structure


def _local(mapping, key, prefix):
    return mapping.setdefault(key, f'{prefix}{len(mapping)}')


def _dependencies(expr):
    if not isinstance(expr, dict):
        return set()
    refs = {expr[k] for k in ('field', 'metric', 'axis', 'anchor') if k in expr}
    for arg in expr.get('args', []):
        refs.update(_dependencies(arg))
    return refs


def _selected(pkg, table, keys, path):
    index = {item['id']: item for item in pkg.get(table, [])}
    return [lookup(index, key, path) for key in keys]


def _bind_amounts(value, params, path):
    if isinstance(value, list):
        return [_bind_amounts(item, params, err.child(path, i)) for i, item in enumerate(value)]
    if isinstance(value, dict):
        if value.keys() == {'param'}:
            n = lookup(params, value['param'], path + '/param')
            require(type(n) is int, path, 'integer parameter required', err.E_TYPE_MISMATCH)
            return n
        return {k: _bind_amounts(v, params, err.child(path, k)) for k, v in value.items()}
    return value


class _Scope:
    def __init__(self, pkg, path, preset, report):
        self.path = path
        self.origin = path
        self.root = '/packages/' + pkg['package']['id']
        self.sources = {}
        self.params = preset.get('params', {})
        self.pkg = pkg
        self.bp = {name: [] for name in ('types', 'slots', 'initial', 'metrics', 'projections',
                                         'arbitrations', 'transforms', 'semantic_tasks', 'rules')}
        self.slots, self.types, self.metrics, self.states = {}, {}, {}, {}
        self.transforms, self.tasks, self.projections = {}, {}, {}
        self.dependencies = {}
        self.report = report
        report.update(slots=self.slots, types=self.types, metrics=self.metrics,
                      projections=self.projections, transforms=self.transforms, tasks=self.tasks)
        self.bp['types'].append(dict(id='frame', kind='Frame'))
        for spec in pkg.get('types', []):
            self.add_type(spec['id'], spec['kind'])
        for name in pkg.get('audit_tags', []):
            self.add_type(name, 'AuditTag')
        for i, field in enumerate(pkg.get('slots', [])):
            self.sources[f'slots/{i}'] = f'{self.root}/slots/{i}'
            key = _local(self.slots, field['id'], 'f')
            self.bp['slots'].append(dict(field, id=key))

    def add_type(self, name, kind):
        require(name not in self.types, self.path, 'duplicate type', err.E_AMBIGUOUS_SYMBOL)
        key = _local(self.types, name, 't')
        self.bp['types'].append(dict(id=key, kind=kind))

    def expr(self, source, field):
        return expressions.parse(source, slots=self.slots, metrics=self.metrics,
                                 params=self.params, path=self.path + '/' + field)

    def mark(self, table, spec):
        self.path = self.paths[table, spec['id']]
        self.sources[f'{table}/{len(self.bp[table])}'] = self.path

    def reads(self, roots):
        found = set(roots)
        pending = list(found)
        while pending:
            for dep in self.dependencies.get(pending.pop(), ()):
                if dep not in found:
                    found.add(dep)
                    pending.append(dep)
        return sorted(found)

    def initial(self, priors):
        for i, prior in enumerate(priors):
            self.path = f'{self.origin}/initial_priors/{i}'
            fields = lookup(self.pkg.get('prior_slots', {}), prior['kind'], self.path)
            values = [prior['text']] if 'text' in prior else [prior[k] for k in ('name', 'role', 'impression')]
            require(len(fields) == len(values), self.path, 'prior does not fit declared slots', err.E_TYPE_MISMATCH)
            for name, value in zip(fields, values):
                self.sources[f'initial/{len(self.bp["initial"])}'] = self.path
                self.bp['initial'].append(dict(id=lookup(self.slots, name, self.path), value=value))
        self.path = self.origin

    def add_metrics(self, names):
        specs = _selected(self.pkg, 'metrics', names, self.path)
        for name in names:
            _local(self.metrics, name, 'm')
        for i, slot in enumerate(self.bp['slots']):
            if 'axis' in slot:
                slot['axis'] = lookup(self.metrics, slot['axis'], f'{self.root}/slots/{i}/axis')
        for spec in specs:
            self.mark('metrics', spec)
            name, kind = spec['id'], spec['type']
            key = self.metrics[name]
            item = dict(id=key, kind=kind)
            if 'unit' in spec:
                item['unit'] = spec['unit']
            if kind == 'Derived':
                ast = self.expr(spec['expr'], 'expr')
                self.dependencies[key] = _dependencies(ast)
                states = self.states[name] = {}
                intervals = []
                for lo, hi, state in spec['states']:
                    intervals.append([lo, hi, _local(states, state, 'v')])
                item.update(target=lookup(self.types, spec['target'], self.path), expr_ast=ast, states=intervals)
                if 'axis' in spec:
                    axis = lookup(self.metrics, spec['axis'], self.path)
                    require(axis in self.dependencies[key], self.path, 'axis not read by formula', err.E_TYPE_MISMATCH)
                if 'fields' in spec:
                    fields = [self.slots[f] for f in spec['fields']]
                    require(len(fields) == len(set(fields)) and
                            set(fields) == self.dependencies[key].intersection(self.slots.values()),
                            self.path + '/fields', 'inexact fields declaration', err.E_TYPE_MISMATCH)
            elif kind == 'IntegratedCounter':
                axis, source = (lookup(self.metrics, spec[k], self.path) for k in ('axis', 'source'))
                item.update(axis=axis, source=source, weight_ast=self.expr(spec['weight_expr'], 'weight_expr'))
                self.dependencies[key] = {axis, source}
            else:
                item.update({k: spec[k] for k in ('initial', 'min', 'max') if k in spec})
            self.bp['metrics'].append(item)

    def projection(self, spec, identity, *, bound_guard=None):
        if identity in self.projections:
            return self.projections[identity]
        key = _local(self.projections, identity, 'p')
        if bound_guard is None:
            self.mark('projections', spec)
        if 'cost_unit' in spec:
            self.bp.setdefault('cost_units', {})[key] = spec['cost_unit']
        require(spec['anonymize_unidentified'] is True, self.path, 'unidentified records must stay anonymous',
                err.E_CAPABILITY_UNGRANTED)
        levels = []
        for i, level in enumerate(spec['lod_levels']):
            fields = sorted(lookup(self.slots, f, self.path) for f in level['fields'])
            levels.append(dict(id=f'l{i}', cost=level['cost'], fields=fields))
        guard = (self.expr(spec.get('eligibility_expr', True), 'eligibility_expr')
                 if bound_guard is None else bound_guard)
        limits = spec.get('limits', dict(max_hops=2, max_visited_nodes=20, max_bytes=8192))
        self.bp['projections'].append(dict(id=key, input='frame', output='frame',
                                           eligibility_ast=guard, levels=levels, limits=limits))
        self.dependencies[key] = _dependencies(guard) | {f for level in levels for f in level['fields']}
        return key

    def arbitration(self, spec):
        self.mark('arbitrations', spec)
        mode = spec['mode']
        if mode == 'proportional_share':
            policy = {'remainder': spec['remainder']}
        else:
            policy = dict(preempt_threshold=spec['preempt_threshold'])
            if mode == 'single_focus_preempt':
                policy.update(release_to=spec['release_to'], request=spec['request'])
        records = self.bp['arbitrations']
        records.append(dict(id=f'a{len(records)}', mode=mode, policy=policy, tie_breaker='permitted_features',
                            capacity_metric=lookup(self.metrics, spec['capacity_metric'], self.path),
                            score_ast=self.expr(spec['score_expr'], 'score_expr')))

    def transform(self, spec):
        self.mark('transforms', spec)
        key = _local(self.transforms, spec['id'], 'x')
        require(not spec.get('conservation'), self.path, 'managed transfers not implemented',
                err.E_CONSERVATION_UNDECLARED)
        item = dict(id=key, op=spec['op'], selector=lookup(self.slots, spec['selector'], self.path),
                    conservation=[], limits=spec.get('limits', dict(max_nodes=20, max_bytes=8192)))
        if spec['op'] == 'Merge':
            edge = spec.get('link_edge', spec.get('conflict_edge'))
            item['policy'] = dict(mode=spec['policy'], edge_type=lookup(self.types, edge, self.path))
        else:
            mode = item['mode'] = spec['mode']
            if mode in ('lossy_summary', 'edge_reduction'):
                item['policy'] = dict(target_type=lookup(self.types, spec['target_type'], self.path))
            elif mode == 'semantic_reconstruct':
                item['policy'] = dict(audit_tag=lookup(self.types, spec['audit_tag'], self.path))
            else:
                item['policy'] = spec.get('policy', {})
        self.bp['transforms'].append(item)

    def task(self, spec, contracts):
        self.mark('semantic_tasks', spec)
        key = _local(self.tasks, spec['id'], 'k')
        projection = lookup(self.projections, spec['projection'], self.path)
        require(('append_to' in spec) != ('reducer' in spec), self.path, 'expected one result binding')
        if 'append_to' in spec:
            subject = lookup(self.slots, spec['append_to'], self.path)
            reducer = {'append_to': subject}
        else:
            reducer = lookup(self.transforms, spec['reducer'], self.path)
            subject = self.bp['transforms'][int(reducer[1:])]['selector']
        self.bp['semantic_tasks'].append(dict(
            id=key, execution=spec['level'], projection=projection, reducer=reducer,
            contract_ref=_local(contracts, spec['contract_ref'], 'c'),
            limits=spec.get('limits', dict(max_bytes=8192, max_output_tokens=1024)),
            reads=self.reads(self.dependencies[projection] | {subject}), writes=[subject],
            audit_tags_allowed=sorted(lookup(self.types, tag, self.path) for tag in spec['audit_tags_allowed'])))

    def rule(self, trigger, effects, guard=True, limits=None):
        self.sources[f'rules/{len(self.bp["rules"])}'] = self.path
        ast = self.expr(guard, 'trigger_expr' if '/semantic_tasks/' in self.path else 'guard_expr')
        reads, writes, actions = _dependencies(ast), set(), []
        event = dict(trigger)
        if 'metric' in event:
            name = event['metric']
            event['metric'] = lookup(self.metrics, name, self.path)
            reads.add(event['metric'])
            if event['kind'] == 'transition':
                for side in ('from', 'to'):
                    event[side] = lookup(lookup(self.states, name, self.path), event[side], self.path)
        if 'projection' in event:
            event['projection'] = lookup(self.projections, event['projection'], self.path)
            reads.update(self.dependencies[event['projection']])
        for effect in effects:
            if 'bind' in effect:
                target = lookup(self.slots, effect['bind'], self.path)
                source = lookup(self.slots, effect['from_field'], self.path)
                reads.add(target)
                writes.add(target)
                actions.append(dict(bind=target, from_field=source))
            elif 'append_to' in effect:
                target = lookup(self.slots, effect['append_to'], self.path)
                fields = sorted(lookup(self.slots, name, self.path) for name in effect['fields'])
                reads.add(target)
                writes.add(target)
                actions.append(dict(append_to=target, fields=fields, max_entries=effect['max_entries']))
            elif 'task' in effect:
                key = lookup(self.tasks, effect['task'], self.path)
                task = self.bp['semantic_tasks'][int(key[1:])]
                reads.update(task['reads'])
                writes.update(task['writes'])
                actions.append(dict(task=key))
            else:
                key = lookup(self.transforms, effect['transform'], self.path)
                selector = self.bp['transforms'][int(key[1:])]['selector']
                reads.add(selector)
                writes.add(selector)
                actions.append(dict(transform=key))
        records = self.bp['rules']
        records.append(dict(id=f'r{len(records)}', trigger=event, guard_ast=ast, reads=self.reads(reads),
                            writes=sorted(writes), effects=actions, limits={'max_steps': 32} if limits is None else limits))

    def populate(self, preset, resolver, bindings, contracts):
        tasks, fallback = select_tasks(self.pkg, preset, resolver, bindings.levels, self.path)
        self.report['fallback'] = fallback
        selected = {k: set(preset['attach_' + k]) for k in schema.ATTACHMENTS}
        selected.pop('tasks')
        selected['semantic_tasks'] = {spec['id'] for spec in tasks}
        selected['projections'].update(req['projection'] for req in preset['capability_requests'])
        selected['rules'].update(fallback.values())
        self.paths, used = {}, set()
        self.pkg = dict(self.pkg)
        for table, names in selected.items():
            rows = self.pkg[table] = list(self.pkg.get(table, []))
            for i, row in enumerate(rows):
                if row['id'] not in names or (table == 'transforms' and row.get('task') in fallback):
                    continue
                p = self.paths[table, row['id']] = f'{self.root}/{table}/{i}'
                used.update(k for k, _ in _references(row, p))
                rows[i] = _bind_amounts(row, self.params, p)
        used.update(k for k, _ in _references(preset['capability_requests'], self.path))
        preset['capability_requests'] = _bind_amounts(preset['capability_requests'], self.params, self.path)
        for key, p in self.report['parameter_sources'].items():
            if not p.startswith('/parameters/'):
                require(key in used, (self.origin if p.startswith('/overrides/') else self.root) + p,
                        'parameter override unused in selected plan')
        self.add_metrics(preset.get('attach_metrics', []))
        projections = list(preset.get('attach_projections', []))
        projections.extend(req['projection'] for req in preset.get('capability_requests', []))
        for spec in _selected(self.pkg, 'projections', projections, self.path):
            self.projection(spec, spec['id'])
        for spec in _selected(self.pkg, 'arbitrations', preset.get('attach_arbitrations', []), self.path):
            self.arbitration(spec)
        for spec in _selected(self.pkg, 'transforms', preset.get('attach_transforms', []), self.path):
            if spec.get('task') in fallback:
                continue
            self.transform(spec)
            if 'trigger_transition' in spec:
                self.rule(dict(kind='transition', **spec['trigger_transition']), [dict(transform=spec['id'])])
            elif 'trigger' in spec:
                self.rule(declarations.trigger(spec['trigger'], self.path), [dict(transform=spec['id'])])
        for spec in _selected(self.pkg, 'semantic_tasks', [s['id'] for s in tasks], self.path):
            self.task(spec, contracts)
            trigger = (dict(kind='frame', projection=spec['projection']) if 'trigger_expr' in spec
                       else declarations.trigger(spec['trigger'], self.path))
            self.rule(trigger, [dict(task=spec['id'])], spec.get('trigger_expr', True))
        names = [*preset.get('attach_rules', []), *fallback.values()]
        require(len(set(names)) == len(names), self.origin, 'duplicate fallback rule', err.E_AMBIGUOUS_SYMBOL)
        for spec in _selected(self.pkg, 'rules', names, self.path):
            self.mark('rules', spec)
            self.rule(declarations.trigger(spec['trigger'], self.path),
                      spec['effects'], spec.get('guard_expr', True), spec.get('limits'))


@dataclass(frozen=True)
class Candidate:
    """Not authorized to run. Only verify() with an independent context admits it."""
    ir: dict
    report: dict


def _build(story, resolver, bindings):
    scopes, routes, grants = [], [], []
    meta = dict(scopes=scopes, routes=routes, grants=grants)
    plans, worlds, requests = {}, {}, {}
    report = dict(instances={}, contracts={}, channels={}, conditions={})
    objects = {}
    count = 0
    expanded_bytes = 0

    def account(obj):
        nonlocal expanded_bytes
        expanded_bytes += len(canonical.canonical_bytes(obj.bp))
        require(expanded_bytes <= canonical.MAX_BYTES, obj.origin, 'expanded plan byte limit',
                err.E_BUDGET_EXCEEDED)

    def allocate(name, path, package, preset, kind):
        gen = bindings.generations.get(name)
        require(type(gen) is int and gen > 0, path, 'missing host binding', err.E_CAPABILITY_UNGRANTED)
        require(name not in report['instances'], path, 'duplicate scope owner', err.E_AMBIGUOUS_SYMBOL)
        index = len(scopes)
        scope, bp = f's{index}', f'b{index}'
        scopes.append(dict(id=scope, gen=gen, blueprint=bp))
        details = report['instances'][name] = dict(scope=scope, blueprint=bp, kind=kind,
                                                   params=preset.get('params', {}))
        obj = _Scope(resolver.packages[package], path, preset, details)
        objects[bp] = obj
        plans[bp] = obj.bp
        return obj

    for i, world in enumerate(story.get('world_scopes', [])):
        path = f'/world_scopes/{i}'
        package, _, t = resolver.resolve(world['kind'], 'types', path + '/kind')
        require(t['kind'] == 'Node', path, 'world requires a node type', err.E_TYPE_MISMATCH)
        worlds[world['id']] = allocate(world['id'], path, package, {}, world['kind'])
        account(worlds[world['id']])
    for i, entity in enumerate(story.get('entities', [])):
        path = f'/entities/{i}'
        package, name, _ = resolver.resolve(entity['preset'], 'presets', path + '/preset')
        trace = {}
        try:
            preset = expand(resolver.packages[package], name, entity.get('overrides', {}), trace=trace)
            count += sum(len(v) for v in preset.values() if type(v) is list)
            require(count <= MAX_INSTANCES, path, 'aggregate attachment limit', err.E_BUDGET_EXCEEDED)
            obj = allocate(entity['id'], path, package, preset, preset['scope_kind'])
            obj.report.update(trace, preset=entity['preset'])
            obj.initial(entity.get('initial_priors', []))
            obj.populate(preset, resolver, bindings, report['contracts'])
        except err.VerifierError as exc:
            def located(d):
                source = d.path
                if d.stage == 'expand':
                    source = (path if source.startswith('/overrides/') else '/packages/' + package) + source
                return err.Diagnostic(d.stage, d.path, d.code, d.message, source, tuple(trace.get('preset_chain', ())))
            raise err.VerifierError(*(located(d) for d in exc.diagnostics)) from None
        for j, req in enumerate(preset.get('capability_requests', [])):
            endpoint = f"{entity['id']}.{req['slot']}"
            require(endpoint not in requests and req['action'] == 'INGEST', path,
                    'expected unique inbound request', err.E_CAPABILITY_UNGRANTED)
            port = f'in{j}'
            obj.bp['slots'].append(dict(id=port, kind='Inlet', frame='frame',
                                        projection=obj.projections[req['projection']]))
            requests[endpoint] = dict(policy=f"{package}.{req['projection']}", inlet=port, receiver=obj,
                                      projection=_selected(obj.pkg, 'projections', [req['projection']], path)[0],
                                      target=obj.report['scope'], limits=req.get('limits', {}))
        account(obj)

    for i, wire in enumerate(story.get('wiring', [])):
        path = f'/wiring/{i}'
        for endpoint in wire['to_entity_slots']:
            request, pair = check_route(resolver, wire, endpoint, bindings, worlds, requests, path)
            source = worlds[wire['from_scope']]
            projection = request['projection']
            receiver = request['receiver']
            local = receiver.projections[projection['id']]
            guard = receiver.bp['projections'][int(local[1:])]['eligibility_ast']
            for name, field in receiver.slots.items():
                if field in receiver.dependencies[local]:
                    require(lookup(source.slots, name, path) == field, path,
                            'v8-draft requires matching frame layouts', err.E_TYPE_MISMATCH)
            identity = wire['out_policy'] + '@' + canonical.digest([projection, guard])
            key = source.projection(projection, identity, bound_guard=guard)
            limits = {k: v for k, v in wire['constraints'].items() if k != 'allow_cycle'}
            require(all(k in limits and 0 < limits[k] <= v for k, v in request['limits'].items()),
                    path, 'route exceeds request', err.E_CAPABILITY_UNGRANTED)
            grants.extend(dict(g) for g in pair)
            routes.append(dict(channel=_local(report['channels'], wire['channel'], 'ch'),
                               source=source.report['scope'], target=request['target'], projection=key,
                               inlet=request['inlet'], limits=limits,
                               valid_while=_local(report['conditions'], wire['valid_while_edge'], 'cond'),
                               out_grant=pair[0]['id'], in_grant=pair[1]['id']))
    require(not requests, '/wiring', 'unconnected required inlet', err.E_CAPABILITY_UNGRANTED)
    kinds = {k for bp in plans.values() for rule in bp['rules'] for effect in rule['effects'] for k in effect}
    version = FRAME_BIND_VERSION if 'bind' in kinds else FRAME_JOURNAL_VERSION if 'append_to' in kinds else VERSION
    if any(s['kind'] == 'FrameText' for bp in plans.values() for s in bp['slots']):
        version = FRAME_TEXT_VERSION
    ir = dict(ir_version=version, lockfile=resolver.lockfile(story),
              meta_topology=meta, scope_blueprints=plans)
    canonical.canonical_bytes(ir)
    try:
        _, _, report['budget'] = _structure(ir, limits=getattr(bindings, 'limits', None))
    except err.VerifierError as exc:
        d = exc.diagnostics[0]
        parts = d.path.split('/')
        source, chain = d.path, ()
        if len(parts) >= 5 and parts[1] == 'scope_blueprints':
            obj = objects[parts[2]]
            chain = tuple(obj.report.get('preset_chain', ()))
            source = obj.sources.get('/'.join(parts[3:5]), obj.origin)
            if len(parts) > 5:
                field = parts[5]
                if field.endswith('_ast'):
                    field = 'expr' if field == 'expr_ast' else field[:-4] + '_expr'
                    if field == 'guard_expr' and '/semantic_tasks/' in source:
                        field = 'trigger_expr'
                    source += '/' + field
                elif field == 'policy' and parts[3] == 'arbitrations':
                    source += '/' + '/'.join(parts[6:]) if parts[6:] else ''
                elif field in ('states', 'limits', 'unit', 'initial', 'min', 'max', 'axis', 'selector'):
                    source += '/' + '/'.join(parts[5:])
        raise err.VerifierError(err.Diagnostic('check', d.path, d.code, d.message, source, chain)) from None
    ir['ir_digest'] = canonical.ir_digest(ir)
    ir['artifact_digest'] = canonical.artifact_digest(ir)
    canonical.canonical_bytes(ir)
    canonical.canonical_bytes(report)
    return Candidate(ir, report)


def prepare(assembly, packages, *, bindings: Bindings) -> Candidate:
    """Accept YAML text/bytes or equivalent dicts. No implicit disk access or authority."""
    story = schema.load_assembly(assembly)
    catalog = []
    for i, source in enumerate(packages):
        require(i < 64, '/imports', 'package count limit', err.E_BUDGET_EXCEEDED)
        catalog.append(schema.load_package(source))
    require(len(story.get('entities', [])) + len(story.get('world_scopes', [])) <= 256,
            '', 'assembly size limit', err.E_BUDGET_EXCEEDED)
    resolver = Resolver(story, catalog)
    for owner in sorted(resolver.packages):
        declarations.check_package(resolver, owner)
    try:
        return _build(story, resolver, bindings)
    except (KeyError, TypeError, IndexError) as exc:
        raise err.VerifierError(err.Diagnostic('lower', '', err.E_INVALID_SCHEMA,
                                               f'incomplete declaration: {exc}')) from exc


def compile_story(assembly, packages, *, bindings: Bindings, trust_context) -> dict:
    """Compile against an independently provisioned host snapshot and verify every time."""
    return verify(prepare(assembly, packages, bindings=bindings).ir, trust_context)
