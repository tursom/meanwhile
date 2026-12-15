"""Exact imports and kind-aware, fully spelled symbols for the v8 authoring layer."""

from graphlib import CycleError, TopologicalSorter

from . import canonical, errors as err


def reject(path, code, message):
    raise err.VerifierError(err.Diagnostic('resolve', path, code, message))


def lookup(index, name, path):
    if not isinstance(name, str) or name not in index:
        reject(path, err.E_UNRESOLVED_SYMBOL, f'unresolved symbol: {name!r}')
    return index[name]


class Resolver:
    """A closed catalog: never load a path or fetch a missing package implicitly."""

    def __init__(self, story, packages):
        catalog = {}
        for i, pkg in enumerate(packages):
            name = pkg['package']['id']
            if name in catalog:
                reject(f'/packages/{i}', err.E_AMBIGUOUS_SYMBOL, f'duplicate package {name}')
            catalog[name] = pkg
        self.packages = {}
        self.visible = {}
        pending = [(None, story)]
        while pending:
            owner, manifest = pending.pop()
            imports = self.visible[owner] = set()
            for i, item in enumerate(manifest.get('imports', [])):
                path = f'/imports/{i}' if owner is None else f'/packages/{owner}/imports/{i}'
                name = item['package']
                pkg = lookup(catalog, name, path)
                if name in imports or pkg['package']['version'] != item['version']:
                    reject(path, err.E_AMBIGUOUS_SYMBOL, f'duplicate or conflicting version for {name}')
                imports.add(name)
                if name not in self.packages:
                    self.packages[name] = pkg
                    pending.append((name, pkg))
        try:
            TopologicalSorter({k: v for k, v in self.visible.items() if k is not None}).prepare()
        except CycleError:
            reject('/imports', err.E_CYCLIC_DEPENDENCY, 'package import cycle')
        self.exports = {}
        for name, pkg in self.packages.items():
            for table in ('slots', 'metrics', 'arbitrations', 'rules', 'semantic_tasks', 'transforms'):
                names = [row['id'] for row in pkg.get(table, [])]
                if len(names) != len(set(names)):
                    reject(f'/packages/{name}/{table}', err.E_AMBIGUOUS_SYMBOL, 'duplicate declaration')
            if {r['id'] for r in pkg.get('slots', [])} & {m['id'] for m in pkg.get('metrics', [])}:
                reject(f'/packages/{name}', err.E_AMBIGUOUS_SYMBOL, 'slot and metric names overlap')
            for table in ('types', 'projections', 'channels', 'contracts', 'presets'):
                records = pkg.get(table, [])
                symbols = records.items() if isinstance(records, dict) else ((r['id'], r) for r in records)
                for symbol, record in symbols:
                    key = f'{name}.{symbol}'
                    if key in self.exports:
                        reject('/packages', err.E_AMBIGUOUS_SYMBOL, f'duplicate export {key}')
                    self.exports[key] = (name, symbol, table, record)

    def resolve(self, spelling, table, path, *, owner=None):
        name, symbol, actual, record = lookup(self.exports, spelling, path)
        if actual != table or (name != owner and name not in self.visible[owner]):
            reject(path, err.E_UNRESOLVED_SYMBOL, f'not a visible {table} export: {spelling}')
        return name, symbol, record

    def contract(self, ref, owner, level, path):
        spelling, _, version = ref.partition('@')
        name, _, contract = self.resolve(spelling, 'contracts', path, owner=owner)
        if version != self.packages[name]['package']['version']:
            reject(path, err.E_UNRESOLVED_SYMBOL, 'contract version mismatch')
        if contract['level'] != level:
            reject(path, err.E_ILLEGAL_ISOLATION_DOWNGRADE, 'contract level mismatch')

    def lockfile(self, assembly):
        return {'assembly_cid': canonical.digest(assembly),
                'packages': [dict(pkg['package'], cid=canonical.digest(pkg))
                             for _, pkg in sorted(self.packages.items())]}
