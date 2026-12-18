"""Public differences between two sets of locked declarations, keyed by qualified name."""
from .workspace import digest


def documents(state):
    return {doc['pack']['id']: doc for doc in state['docs']}


def package(doc):
    return {**doc['pack'], 'digest': digest(doc), 'requires': doc.get('requires', [])}


def changes(before, after, roots_before, roots_after):
    for key in sorted(before.keys() | after.keys()):
        old, new = before.get(key), after.get(key)
        if not old:
            op = 'add'
        elif not new:
            op = 'remove'
        elif digest(old) != digest(new):
            a, b = old['pack']['version'], new['pack']['version']
            op = 'upgrade' if a < b else 'restore' if a > b else 'replace_same_version'
        elif (key in roots_before) != (key in roots_after):
            op = 'retain_root' if key in roots_after else 'restore_dependency'
        else:
            continue
        yield {**(new or old)['pack'], 'op': op}


def _components(old, new, path, migrations, blockers):
    if old is None:
        return 'reuse'
    if new is None:
        blockers.append(f'component_removal: {path}')
        return 'blocked'
    for field, default in [('target', None), ('role', 'primary'), ('ephemeral', False), ('edge_index', False)]:
        if old.get(field, default) != new.get(field, default):
            blockers.append(f'unsupported_component_change: {path}.{field}')
            return 'blocked'
    if migrations:
        return 'migrate'
    left, right = old.get('fields', {}), new.get('fields', {})
    for field, schema in left.items():
        if field not in right or schema['type'] != right[field]['type']:
            blockers.append(f'migration_required: {path}.{field}')
            return 'blocked'
    if any('default' in right[f] for f in right.keys() - left.keys()):
        return 'backfill'
    return 'validate'


def _declarations(doc):
    for section, value in doc.items():
        if section in ('format', 'pack', 'requires'):
            continue
        if section == 'installation':
            yield (section, 'installation'), value
        elif isinstance(value, list):
            for i, item in enumerate(value):
                yield (section, str(i)), item
        elif isinstance(value, dict):
            for name, item in value.items():
                yield (section, name), item


def differences(before, after, roots_before, roots_after, transforms, *, undo=False):
    blockers, warnings = [], []
    diff = {'changes': list(changes(before, after, roots_before, roots_after)),
            'roots': {'before': sorted(roots_before), 'after': sorted(roots_after)},
            'dependencies': [], 'data': [], 'behavior': [], 'permissions': [], 'indexes': []}
    packages = {'added': [], 'reused': [], 'changed': [], 'removed': []}
    for key in sorted(before.keys() | after.keys()):
        old, new = before.get(key, {}), after.get(key, {})
        if digest(old) == digest(new):
            packages['reused'].append(key)
            continue
        packages['added' if not old else 'removed' if not new else 'changed'].append(key)
        diff['dependencies'].append({'id': key, 'before': package(old) if old else None,
                                     'after': package(new) if new else None})
        left, right = dict(_declarations(old)), dict(_declarations(new))
        for section, name in sorted(left.keys() | right.keys()):
            a, b = left.get((section, name)), right.get((section, name))
            if digest(a) == digest(b):
                continue
            path = f'{key}.{section}.{name}'
            entry = {'path': path, 'op': 'add' if a is None else 'remove' if b is None else 'change',
                     'before': a, 'after': b, 'handling': 'reuse' if undo else 'validate'}
            if section == 'components':
                if not undo:
                    entry['handling'] = _components(a, b, path, f'{key}.{name}' in transforms, blockers)
                diff['data'].append(entry)
            elif section in ('indexes', 'search_indexes'):
                if not undo:
                    entry['handling'] = 'rebuild'
                diff['indexes'].append(entry)
            elif section in ('enums', 'extend_enums', 'installation', 'migrations'):
                diff['data'].append(entry)
            else:
                diff['behavior'].append(entry)
                if section == 'reactions' and b:
                    warnings.append(f'reaction_subscription: {path} on {b["on"]}')
            if section in ('capabilities', 'scope_facets', 'actions', 'views', 'queries'):
                diff['permissions'].append(entry)
                # A new package may declare protected operations (e.g. inventory).
                # Installation grants no permissions or bindings. Never repurpose
                # a protected operation in an existing package through this path.
                if not undo and any((v or {}).get('privileged') or (v or {}).get('required_perm') == 'system_sync'
                                    for v in (a, b)):
                    if not old:
                        warnings.append(f'protected_declaration: {path}')
                    else:
                        blockers.append(f'trusted_change_required: {path}')
    if diff['behavior']:
        warnings.append('review_existing_actions_and_views')
    return packages, diff, blockers, warnings
