"""Resolve pinned core.StudioViews declarations for the Studio workbench."""

from __future__ import annotations

from typing import Any

import studio_views as engine_studio_views


def _type_versions(state: dict) -> dict[str, str]:
    defs = state.get('definitions') or {}
    versions = dict(defs.get('stdlib') or {})
    for name, info in (defs.get('modules') or {}).items():
        if isinstance(info, dict) and isinstance(info.get('version'), str):
            versions[name] = info['version']
    return versions


def _has_type(state: dict, qualified: str) -> bool:
    defs = state.get('definitions') or {}
    for bucket in ('nodes', 'edges', 'components', 'properties', 'structs', 'types'):
        if qualified in (defs.get(bucket) or {}):
            return True
    graph = state.get('graph') or {}
    for group in ('nodes', 'edges'):
        for entry in (graph.get(group) or {}).values():
            if isinstance(entry, dict) and entry.get('type') == qualified:
                return True
    return False


def _when_matches(when: dict | None, state: dict, collection_ids: set[str]) -> bool:
    if not when:
        return True
    if when.get('has_type') and not _has_type(state, when['has_type']):
        return False
    if when.get('has_collection') and when['has_collection'] not in collection_ids:
        return False
    return True


def resolve(state: dict, collections: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Resolve active workspace skeleton and additive contributions from pinned packages."""
    catalog = state.get('resources', {}).get('catalog')
    if not isinstance(catalog, dict) or not isinstance(catalog.get('resources'), dict):
        return None
    if not any(item.get('type') == 'core.StudioViews' for item in catalog['resources'].values()):
        return None
    try:
        ordered = engine_studio_views.validate_catalog(catalog, type_versions=_type_versions(state))
    except (KeyError, TypeError, ValueError) as exc:
        return {'format': 'studio.views/1', 'error': str(exc)}
    if not ordered:
        return None

    collection_ids = {row['id'] for row in collections if isinstance(row, dict) and 'id' in row}
    workspace: dict[str, Any] | None = None
    labels: dict[str, str] = {}
    outline_map: dict[str, dict[str, Any]] = {}
    panels: list[dict[str, Any]] = []
    inspectors: list[dict[str, Any]] = []

    for pkg in ordered:
        if pkg.workspace is not None:
            workspace = pkg.workspace.model_dump(exclude_none=True)
        labels.update(pkg.labels)
        for rule in pkg.outline:
            outline_map[rule.group] = rule.model_dump(exclude_none=True)
        for panel in pkg.panels:
            dumped = panel.model_dump(exclude_none=True)
            if _when_matches(dumped.get('when'), state, collection_ids):
                panels.append(dumped)
        for inspector in pkg.inspectors:
            inspectors.append(inspector.model_dump(exclude_none=True))

    panels.sort(key=lambda item: (item.get('order', 0), item['id']))
    inspectors.sort(key=lambda item: (-item.get('priority', 0), item['id']))
    outline = sorted(
        outline_map.values(),
        key=lambda item: (item.get('order') is None, item.get('order', 0), item['group']),
    )

    result: dict[str, Any] = {
        'format': 'studio.views/1',
        'packages': [pkg.id for pkg in ordered],
        'labels': labels,
        'outline': outline,
        'panels': panels,
        'inspectors': inspectors,
    }
    if workspace is not None:
        result['workspace'] = workspace
    return result
