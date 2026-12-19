"""Workspace-wide Studio overrides. Only the blueprint baseline is revision-scoped."""
from hashlib import sha256
import hmac
import json
from pathlib import Path
from uuid import uuid4

from pydantic import ValidationError

from meanwhile.contracts import ErrorCode
from meanwhile.contracts.protocol import DTO
from meanwhile.contracts.studio import StudioConfig, StudioConfigResult, StudioConfigUpdate, StudioViewBundle

from .local import LocalWorkspaces, publish, usage
from .studio_assets import presets, read_view, views
from .studio_validation import validate_override
from .workspace import MeanwhileError, digest


class _Override(DTO):
    version: str
    config: StudioConfig | None


class StudioConfigurations:
    def __init__(self, host: LocalWorkspaces, key: str, packs: Path):
        self.host, self.key, self.packs = host, key, packs
        self.path = host.path(key) / 'studio.json'

    def _load(self, warnings: list[str]) -> _Override:
        try:
            data = self.path.read_bytes()
        except FileNotFoundError:
            return _Override(version='initial', config=None)
        try:
            return _Override.model_validate_json(data)
        except ValidationError:
            # Keep the editor usable without letting a pre-corruption draft overwrite the file.
            warnings.append('invalid studio.json; ignoring workspace override')
            return _Override(version=sha256(data).hexdigest(), config=None)

    def _revision(self, instance: str | None, version: str) -> str:
        if instance is None:
            # No public instance identity on legacy manifests. Bind even the first CAS
            # to this installation without minting an ID on GET or exposing the key.
            instance = hmac.digest(self.host.approval_key(self.key), b'meanwhile.v2.studio.cas', 'sha256').hex()
        return digest(['studio', instance, version])

    def _snapshot(self, branch, at):
        info = self.host.open(self.key)
        state = self.host.engine.blueprint(self.key, {'cmd': 'blueprint_state', 'branch': branch, 'at': at})
        return info.get('instance_id'), state

    def _result(self, branch, instance, state, saved, warnings):
        packages = {doc['pack']['id'] for doc in state['docs']}
        available_views = views(self.packs, packages, warnings)
        if saved.config is not None:
            configs, source = [saved.config], 'custom'
        else:
            configs = presets(self.packs, packages, warnings)
            source = 'composed' if configs else 'fallback'
        return StudioConfigResult(instance_id=instance, branch=branch, at=state['revision'], lock_id=state['lock_id'],
                                  config_revision=self._revision(instance, saved.version), source=source,
                                  configs=configs, views=available_views, warnings=warnings)

    def get(self, branch: str, at: int | None) -> StudioConfigResult:
        instance, state = self._snapshot(branch, at)
        warnings = []
        saved = self._load(warnings)
        return self._result(branch, instance, state, saved, warnings)

    def view(self, branch: str, at: int | None, view_id: str) -> StudioViewBundle:
        _, state = self._snapshot(branch, at)
        packages = {doc['pack']['id'] for doc in state['docs']}
        bundle = read_view(self.packs, packages, view_id)
        if bundle is None:
            raise MeanwhileError(ErrorCode.NOT_FOUND, f'studio view not available: {view_id}')
        return bundle

    def put(self, body: StudioConfigUpdate) -> StudioConfigResult:
        """Called inside the owner's WorkspaceUnitOfWork writer and quota reservation."""
        instance, state = self._snapshot(body.branch, None)
        current = self._revision(instance, self._load([]).version)
        if body.expected_lock_id != state['lock_id'] or body.expected_config_revision != current:
            raise MeanwhileError(ErrorCode.VERSION_CONFLICT, 'blueprint lock or Studio configuration changed')
        if body.config is not None:
            validate_override(body.config, self.host.studio_at(self.key, body.branch, state['revision']))
        # Even repeated resets need distinct versions; never unlink the CAS record.
        saved = _Override(version=uuid4().hex, config=body.config)
        result = self._result(body.branch, instance, state, saved, [])
        data = json.dumps(saved.model_dump(), ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode()
        with self.host.lock:
            if self.host.quota is not None and usage(self.host.root, reserve=True) + len(data) > self.host.quota():
                raise MeanwhileError(ErrorCode.BUDGET_EXCEEDED, 'insufficient disk quota')
            publish(self.path, data)
        return result
