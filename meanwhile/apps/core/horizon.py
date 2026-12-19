"""Project one authorized native result, never evaluate guide conditions in Python."""
from pathlib import Path

from meanwhile.contracts import AffordanceDetail, AffordanceRequest, HorizonFrame, HorizonRequest
from meanwhile.contracts.horizon import HorizonCoordinate
from meanwhile.contracts.protocol import Permission
from meanwhile.contracts.studio import StudioConfig

from .local import LocalWorkspaces
from .studio_assets import presets


_PERMS: dict[str, list[Permission]] = {
    'manage': ['read'],
    'game': ['read', 'write'],
    'author': ['read', 'write', 'author'],
    'collab': ['read', 'write', 'approve'],
    'session': ['read', 'write', 'author', 'approve'],
}


def _title(config: StudioConfig) -> str | None:
    if config.get('title'):
        return config['title']
    desk = config['workspace']
    for tab in desk['default_tabs']:
        page = desk['pages'].get(tab['page'])
        if page:
            return page['title']
    return None


def _supplement(config: StudioConfig, actions, views=()):
    # Match only operations already returned by the redacting evaluator. A preset
    # cannot add an action, execute a query or change a binding.
    labels = config.get('labels', {}).get('ops', {}).copy()
    for action in config.get('actions', {}).values():
        if action.get('label'):
            labels.setdefault(action['op'], action['label'])
    for action in actions:
        if action.label is None:
            action.label = labels.get(action.op)
    for view in views:
        if view.label is None:
            view.label = labels.get(view.op)
        for module in config.get('modules', {}).values():
            if module['kind'] != 'query' or module['source']['op'] != view.op:
                continue
            if view.label is None:
                view.label = module['title']
            viz = module['viz']
            for field in viz.get('columns', viz.get('fields', [])):
                if field.get('label'):
                    view.fields.setdefault(field['field'], field['label'])


class HorizonService:
    """Request-local reader. Coordinates and credentials come from the host."""

    def __init__(self, host: LocalWorkspaces, key: str, packs: Path, *, principal: str, epoch: int, scope: str):
        self.host, self.key, self.packs = host, key, packs
        self.scope = scope
        self.token = host.authority(key, principal, epoch, _PERMS[scope], write=False)

    def _evaluate(self, body: AffordanceRequest, op: str | None = None) -> dict:
        kind = 'horizon' if op is None else 'affordance'
        params = body.model_dump(exclude={'branch', 'at', 'expected_lock_id'})
        params['token'] = self.token.model_dump()
        if op is not None:
            params['op'] = op
        return self.host.engine.blueprint(self.key, {
            'cmd': 'blueprint_' + kind, 'branch': body.branch, 'at': body.at,
            'expected_lock_id': body.expected_lock_id, kind: params,
        })

    def _docs(self, branch: str, revision: int) -> list[dict]:
        state = self.host.engine.blueprint(self.key, {
            'cmd': 'blueprint_state', 'branch': branch, 'at': revision,
        })
        return state['docs']

    def _presets(self, branch: str, revision: int) -> list[StudioConfig]:
        packages = {doc['pack']['id'] for doc in self._docs(branch, revision)}
        return presets(self.packs, packages, [])

    def horizon(self, body: HorizonRequest, *, pending: int) -> HorizonFrame:
        raw = self._evaluate(body)
        coordinate = HorizonCoordinate(
            workspace=self.key, instance_id=self.host.open(self.key).get('instance_id'), branch=body.branch,
            revision=raw.pop('revision'), lock_id=raw.pop('lock_id'), scopes=list(self.token.scope_grants),
            caller_scope=self.scope, caller_perms=_PERMS[self.scope],
        )
        if raw['graph'] is not None:
            raw['graph'].update(branch=body.branch, lock_id=coordinate.lock_id)
        frame = HorizonFrame(coordinate=coordinate, pending_continuations=pending, **raw)
        if frame.identity.title is None or frame.views or any(a.label is None for a in frame.affordances):
            for config in self._presets(body.branch, coordinate.revision):
                if frame.identity.title is None:
                    frame.identity.title = _title(config)
                _supplement(config, frame.affordances, frame.views)
        return frame

    def affordance(self, op: str, body: AffordanceRequest) -> AffordanceDetail:
        raw = self._evaluate(body, op)
        revision = raw.pop('revision')
        raw.pop('lock_id')
        detail = AffordanceDetail.model_validate(raw)
        if detail.available and detail.label is None:
            for config in self._presets(body.branch, revision):
                _supplement(config, [detail])
        return detail

    def action_hints(self, branch: str, revision: int, actions: tuple[str, ...], *, blocked=False) -> list[str]:
        docs = {doc['pack']['id']: doc for doc in self._docs(branch, revision)}
        hints = []
        for action in actions:
            pack, _, name = action.rpartition('.')
            spec = docs.get(pack, {}).get('actions', {}).get(name, {})
            guide = spec.get('guide') or {}
            text = guide.get('when_blocked' if blocked else 'after')
            if text and text.strip():
                hints.append(text)
        return list(dict.fromkeys(hints))
