"""Resolve an exact document graph, preserving installed documents unless explicitly changed."""
from dataclasses import dataclass, field
from graphlib import CycleError, TopologicalSorter

from meanwhile.contracts import ErrorCode
from meanwhile.contracts.blueprints import BlueprintDraft

from .blueprint_diff import differences, documents, package
from .workspace import MeanwhileError, digest


def conflict():
    return MeanwhileError(ErrorCode.VERSION_CONFLICT, 'blueprint source or candidate changed')


@dataclass
class Plan:
    docs: list[dict] = field(default_factory=list)
    roots: list[str] = field(default_factory=list)
    stages: list[list[dict]] = field(default_factory=list)
    packages: dict = field(default_factory=dict)
    diff: dict = field(default_factory=dict)
    blockers: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def summary(self):
        return {'packages': self.packages, 'diff': self.diff, 'warnings': self.warnings, 'blockers': self.blockers}


def _version(doc):
    return doc['pack']['version']


def closure(target, roots, versions):
    """Collect all exact dependency failures, including installed reverse dependencies."""
    blockers, paths, graph = [], {}, {}
    # Exhaust root paths before checking former dependencies for references of their own.
    pending = [(key, [key]) for key in sorted(target.keys() - roots, reverse=True)]
    pending.extend((key, [key]) for key in sorted(roots, reverse=True))
    while pending:
        key, path = pending.pop()
        if key in graph:
            continue
        doc = target[key]
        paths[key] = path
        graph[key] = []
        for dep in doc.get('requires', []):
            name, version = dep['id'], dep['version']
            graph[key].append(name)
            chain = [*path, f'{name}@{version}']
            if name not in target:
                candidate = versions.get(name, {}).get(version)
                if not candidate:
                    blockers.append(f'missing_dependency: {" -> ".join(chain)}')
                    continue
                target[name] = candidate
            if _version(target[name]) != version:
                blockers.append(f'dependency_conflict: {" -> ".join(chain)} (selected {_version(target[name])})')
            else:
                pending.append((name, chain))
    try:
        list(TopologicalSorter(graph).static_order())
    except CycleError as exc:
        blockers.append(f'dependency_cycle: {" -> ".join(exc.args[1])}')
    referenced = {name for deps in graph.values() for name in deps}
    orphaned = sorted(target.keys() - roots - referenced)
    return blockers, orphaned, paths


def candidates(state, library):
    installed = documents(state)
    roots = set(state['roots'])
    for key, versions in sorted(library.versions.items()):
        old = installed.get(key)
        for version, doc in sorted(versions.items()):
            if not old or (key not in roots and digest(doc) == digest(old)):
                op = 'add'
            elif version > _version(old):
                op = 'upgrade'
            elif version == _version(old) and digest(doc) != digest(old):
                op = 'replace_same_version'
            else:
                continue
            blockers, _, _ = closure({**installed, key: doc}, roots | {key}, library.versions)
            yield {**package(doc), 'op': op, 'blockers': blockers}
    # A locked dependency can become a root even after its library entry is withdrawn.
    for key in sorted(installed.keys() - roots):
        doc = installed[key]
        if digest(library.versions.get(key, {}).get(_version(doc))) != digest(doc):
            yield {**package(doc), 'op': 'add', 'blockers': []}


def _matches(source, target, step):
    if step['from'] != _version(source) or step['to'] != _version(target):
        return False
    pinned = step.get('from_doc_id')
    return pinned == digest(source) if pinned else _version(source) != _version(target)


def _route(old, new, versions, path, blockers):
    """Direct declarations win. Otherwise traverse strictly increasing document versions."""
    key = new['pack']['id']
    direct = [step for step in new.get('migrations', []) if _matches(old, new, step)]
    routes = []
    if direct:
        routes = [[(new, m)] for m in direct]
    else:
        pending = [(new, [])]
        work = 0
        while pending:
            current, suffix = pending.pop()
            for step in current.get('migrations', []):
                work += 1
                if work > 10000:
                    raise MeanwhileError(ErrorCode.BUDGET_EXCEEDED, 'migration path search limit')
                version = step['from']
                source = old if version == _version(old) else versions.get(version)
                if (not source or not _version(old) <= version < _version(current)
                        or not _matches(source, current, step)):
                    continue
                route = [(current, step), *suffix]
                if source is old:
                    routes.append(route)
                else:
                    pending.append((source, route))
    if path:
        def selected(route):
            ids = [m['id'] for _, m in route]
            docs = [digest(d) for d, _ in route]
            return path in (ids, docs, docs[:-1], [s for pair in zip(docs, ids) for s in pair],
                            [s for pair in zip(ids, docs) for s in pair][:-1])
        routes = [r for r in routes if selected(r)]
        if not routes:
            blockers.append(f'unknown_migration_path: {key}')
    if len(routes) > 1:
        choices = [' -> '.join(step['id'] for _, step in route) for route in routes[:16]]
        blockers.append(f'ambiguous_migration_path: {key} {choices}')
    # A compatible automatic upgrade needs no migration. Native validation must prove it.
    return routes[0] if len(routes) == 1 else [(new, None)]


def _intermediate_dependencies(chains, versions, migrations):
    # A linked package may itself require only automatic, compatible upgrades. Pull in
    # its exact intermediate documents when another package's migration needs them.
    # Never split a declared transform or change the endpoints of an unselected package.
    pending = [doc for chain in chains.values() for doc in chain[1:-1]]
    while pending:
        for dep in pending.pop().get('requires', []):
            name, version = dep['id'], dep['version']
            chain = chains.get(name, [])
            if not chain or name in migrations or any(d and _version(d) == version for d in chain):
                continue
            doc = versions.get(name, {}).get(version)
            if (not doc or not chain[0] or not _version(chain[0]) < version < _version(chain[-1])
                    or doc.get('migrations') or chain[-1].get('migrations')):
                continue  # The scheduler reports the exact unsatisfied dependency.
            chain.append(doc)
            chain.sort(key=_version)
            pending.append(doc)


def _schedule(chains, blockers):
    """Solve stage order with lower bounds. Equal times permit jointly switching exact dependencies."""
    # Each chain starts with the installed document (None for additions). A transition
    # i starts a document's interval. Its end is the next transition of the same package.
    starts = {(k, i): i for k, chain in chains.items() for i in range(len(chain))}
    bounds = []
    for key, chain in chains.items():
        for i, doc in enumerate(chain):
            if i:
                bounds.append(((key, i - 1), (key, i), 1))
            if not doc:
                continue
            for dep in doc.get('requires', []):
                name, version = dep['id'], dep['version']
                other = chains.get(name, [])
                indices = [j for j, d in enumerate(other) if d and _version(d) == version]
                if not indices:
                    blockers.append(f'intermediate_dependency: {key}@{_version(doc)} -> {name}@{version}')
                    return []
                bounds.append(((name, indices[0]), (key, i), 0))
                if indices[-1] + 1 < len(other):
                    bounds.append(((key, i + 1), (name, indices[-1] + 1), 0))
    for _ in range(len(starts)):
        changed = False
        for source, dest, gap in bounds:
            if source not in starts or (dest[1] == 0 and starts[source] > 0):
                blockers.append(f'intermediate_dependency_conflict: {source[0]} -> {dest[0]}')
                return []
            if starts[dest] < starts[source] + gap:
                starts[dest] = starts[source] + gap
                changed = True
        if not changed:
            break
    else:
        blockers.append('intermediate_dependency_cycle')
        return []
    stages = []
    count = max(starts.values(), default=0)
    if count > 16:
        raise MeanwhileError(ErrorCode.BUDGET_EXCEEDED, 'too many migration stages')
    for stage in range(1, count):
        docs = []
        for key, chain in sorted(chains.items()):
            index = max(i for i in range(len(chain)) if starts[key, i] <= stage)
            if chain[index]:
                docs.append(chain[index])
        stages.append(docs)
    return stages


def select(state, draft: BlueprintDraft, *, library=None, undo=None):
    before, roots = documents(state), set(state['roots'])
    target = before.copy()
    blockers, warnings, paths, transforms, migrations, stages = [], [], {}, set(), {}, []
    if undo is not None:
        target, roots = documents(undo), set(undo['roots'])
    else:
        for c in draft.changes:
            old = before.get(c.id)
            if c.op == 'add' and old:
                if c.version != _version(old) or c.candidate_digest != digest(old):
                    blockers.append(f'explicit_replacement_required: {c.id}')
                roots.add(c.id)
                continue
            new = library.versions.get(c.id, {}).get(c.version)
            if not new or digest(new) != c.candidate_digest:
                raise conflict()
            if c.op == 'add':
                roots.add(c.id)
            elif (not old or (c.op == 'upgrade' and c.version <= _version(old))
                  or (c.op == 'replace_same_version' and c.version != _version(old))):
                blockers.append(f'invalid_{c.op}: {c.id}')
                continue
            target[c.id] = new
        problems, orphaned, paths = closure(target, roots, library.versions)
        roots.update(orphaned)
        warnings.extend(f'retained_root: {key}' for key in orphaned)
        blockers.extend(problems)
        chains = {}
        for key, doc in sorted(target.items()):
            old = before.get(key)
            chains[key] = [old]
            steps = {}
            if digest(old) != digest(doc):
                route = (_route(old, doc, library.versions[key], draft.paths.get(key), blockers)
                         if old else [(doc, None)])
                for candidate, step in route:
                    chains[key].append(candidate)
                    if step:
                        if step['id'] in steps:
                            blockers.append(f'duplicate_migration_id: {key}.{step["id"]}')
                        steps[step['id']] = step
                        for transform in step['steps']:
                            name = transform['component']
                            transforms.add(name if name.startswith(key + '.') else key + '.' + name)
                        migrations.setdefault(key, []).append({'id': step['id'], 'digest': digest(candidate),
                                                               'version': _version(candidate), 'step': step})
            if key in draft.paths and not steps:
                blockers.append(f'unused_path: {key}')
            for name, params in draft.migration_params.get(key, {}).items():
                if name not in steps or params.keys() - steps[name].get('params', {}).keys():
                    blockers.append(f'unknown_migration_parameters: {key}.{name}')
        if not blockers and any(len(chain) > 2 for chain in chains.values()):
            _intermediate_dependencies(chains, library.versions, migrations)
            stages = _schedule(chains, blockers)
            previous = before
            for stage in [*stages, list(target.values())]:
                current = {doc['pack']['id']: doc for doc in stage}
                _, _, issues, _ = differences(previous, current, (), (), transforms)
                blockers.extend(issues)
                previous = current
        for choice in draft.installation:
            install = target.get(choice.id, {}).get('installation')
            if choice.id not in target or (choice.mode != 'rules_only' and
                                            digest(target[choice.id]) == digest(before.get(choice.id))):
                blockers.append(f'unchanged_installation_target: {choice.id}')
            elif choice.mode != 'rules_only' and (not install or choice.params.keys() - install.get('params', {}).keys()):
                blockers.append(f'invalid_installation: {choice.id}')
        if target.keys() - before.keys() - {c.id for c in draft.installation if c.mode != 'rules_only'}:
            warnings.append('existing_characters_not_initialized')
    packages, diff, problems, risks = differences(before, target, state['roots'], roots, transforms, undo=undo is not None)
    diff.update(dependency_paths=paths, migrations=migrations,
                stages=[[package(d) for d in stage] for stage in stages],
                installation=[choice.model_dump() for choice in draft.installation],
                migration_params=draft.migration_params)
    return Plan([target[k] for k in sorted(target)], sorted(roots), stages, packages, diff,
                list(dict.fromkeys(blockers + problems)), warnings + risks)
