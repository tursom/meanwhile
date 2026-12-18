"""Revision-scoped blueprint selection, simulation, authorization and receipt replay."""
from collections.abc import Callable
import hmac
import logging
from time import monotonic

from pydantic import TypeAdapter, ValidationError

from meanwhile.contracts import ErrorCode
from meanwhile.contracts.blueprints import (
    BlueprintApply, BlueprintDraft, BlueprintEffects, BlueprintPreview, BlueprintResolve, Digest, Name,
)
from meanwhile.contracts.protocol import BudgetLimit, Timeline, U64

from .blueprint_auth import Approvals, Credential, fingerprint, unauthorized
from .blueprint_diff import changes, documents, package
from .blueprint_plan import Plan, candidates, conflict, select
from .local import LocalWorkspaces
from .unit import WorkspaceUnitOfWork
from .workspace import MeanwhileError, canonical, digest


def _collision():
    return MeanwhileError(ErrorCode.IDEMPOTENCY_CONFLICT, 'request ID already used')


def _verified_digest(value):
    try:
        return TypeAdapter(Digest).validate_python(value, strict=True)
    except ValidationError:
        raise MeanwhileError(ErrorCode.INTERNAL_ERROR, 'missing or invalid native blueprint digest') from None


class BlueprintService:
    def __init__(self, host: LocalWorkspaces, key: str, who: Credential, current: Callable[[Credential], bool],
                 *, verified_source: str | None = None):
        self.host, self.key = host, key
        self.info = host.open(key)
        self.auth = Approvals(host.approval_key(key), key, self.info['scopes'], who, current)
        imported = 'source' in self.info or self.info.get('binding_keys') or self.info.get('bridges')
        self.restricted = bool(imported and verified_source is None)
        if verified_source is not None:
            # Imported approvals cannot be replayed via an ordinary HTTP route.
            self.auth.instance = fingerprint('trusted', [self.auth.instance, verified_source])

    def _native(self, cmd, **kwargs):
        return self.host.engine.blueprint(self.key, {'cmd': cmd, **kwargs})

    def _state(self, branch, at=None):
        return self._native('blueprint_state', branch=branch, at=at)

    def installed(self, branch='main', at=None):
        self.auth.check('manage')
        state = self._state(branch, at)
        return {'revision': state['revision'], 'lock_id': state['lock_id'], 'roots': state['roots'],
                'packages': [package(doc) for doc in state['docs']], 'supported': state['supported'] and not self.restricted,
                'undo_available': state.get('undo_target') is not None}

    def updates(self, branch='main'):
        self.auth.check('manage')
        state, library = self._state(branch), self.host.library()
        return {'revision': state['revision'], 'lock_id': state['lock_id'],
                'library_revision': library.catalog()['revision'], 'candidates': list(candidates(state, library))}

    def history(self, branch='main', cursor=None, limit=20):
        self.auth.check('manage')
        if type(limit) is not int or not 1 <= limit <= 100:
            raise MeanwhileError(ErrorCode.SCHEMA_INVALID, 'history limit must be 1..100')
        page = self.host.workspaces.manage(self.key, Timeline(cmd='timeline', branch=branch, cursor=cursor, limit=limit))
        entries, target = [], None
        # Page the native ancestor chain itself. A page of ordinary revisions may have no changes.
        for row in page['entries']:
            if row['parent_rev'] is None:
                continue
            target = target or self._state(branch, row['revision'])
            source = self._state(branch, row['parent_rev'])
            if source['lock_id'] != target['lock_id']:
                delta = list(changes(documents(source), documents(target), source['roots'], target['roots']))
                op = delta[0]['op'] if len(delta) == 1 else 'batch'
                # Only undo may remove a package, demote a root or lower its version.
                # The timeline marker also disambiguates same-version replacements.
                if any(c['op'] in ('remove', 'restore_dependency', 'restore') for c in delta):
                    op = 'undo_blueprint'
                entries.append({'revision': row['revision'], 'parent_rev': row['parent_rev'],
                                'source_lock_id': source['lock_id'], 'target_lock_id': target['lock_id'],
                                'op': row.get('op') or target.get('op') or op, 'changes': delta})
            target = source
        return {'entries': entries, 'next_cursor': page['next_cursor']}

    def _authority(self):
        self.auth.check('author')
        who = self.auth.who
        token = self.host.authority(self.key, who.user_id, who.epoch, ['read', 'write', 'author'], write=True)
        if (token.principal != who.user_id or token.auth_epoch != who.epoch or token.purpose != 'user_write'
                or not token.scope_grants or set(token.scope_grants) != set(self.info['scopes'])
                or any(set(grant.perms) != {'read', 'write', 'author'} or grant.allowed_tags is not None
                       or grant.hidden_comps or grant.redacted_fields for grant in token.scope_grants.values())):
            raise unauthorized()
        return token.model_dump()

    def _plan(self, draft):
        state = self._state(draft.branch)
        if (state['revision'], state['lock_id']) != (draft.expected_rev, draft.source_lock_id):
            raise conflict()
        if not state['supported']:
            return Plan(blockers=['offline_conversion_required']), {}
        if self.restricted:
            return Plan(blockers=['trusted_change_required']), {}
        undo = draft.changes[0].op == 'undo_blueprint'
        if undo:
            if state.get('undo_target') is None:
                return Plan(blockers=['no_blueprint_undo']), {}
            plan = select(state, draft, undo=self._state(draft.branch, state['undo_target']))
            plan.diff['undo_target'] = state['undo_target']
        else:
            plan = select(state, draft, library=self.host.library())
        options = {'migration_params': draft.migration_params,
                   'installation': [item.model_dump() for item in draft.installation],
                   'source_doc_ids': {k: digest(d) for k, d in documents(state).items()}}
        cmd = dict(branch=draft.branch, expected_rev=draft.expected_rev, source_lock_id=draft.source_lock_id,
                   request_id=draft.request_id, docs=plan.docs, roots=plan.roots, stages=plan.stages, undo=undo,
                   options=options, request_digest='', report_digest='', result_digest='', target_lock_id='')
        if plan.stages:
            cmd['stage_ids'] = [{d['pack']['id']: digest(d) for d in stage} for stage in plan.stages]
        return plan, cmd

    def resolve(self, draft: BlueprintDraft):
        self.auth.check('manage')
        plan, cmd = self._plan(draft)
        if plan.blockers:
            return {'status': 'blocked', **plan.summary()}
        if not cmd['undo'] and not plan.diff['changes']:
            return {'status': 'no_change', **plan.summary()}
        target = _verified_digest(self._native('blueprint_resolve', **cmd).get('target_lock_id'))
        self.auth.check('manage')
        proof, expires = self.auth.issue('selection', {'draft': fingerprint('draft', draft.model_dump()),
                                                       'target': target, 'documents': fingerprint('documents', cmd)})
        return {'status': 'resolved', 'selection': proof, 'expires_at': expires,
                'target_lock_id': target, **plan.summary()}

    def _simulate(self, body, selection, token):
        self.auth.live(selection)
        draft = body.draft
        if selection['draft'] != fingerprint('draft', draft.model_dump()):
            raise unauthorized()
        plan, cmd = self._plan(draft)
        if plan.blockers or selection['documents'] != fingerprint('documents', cmd):
            raise conflict()
        cmd.update(target_lock_id=selection['target'], token=token)
        plan_hash = fingerprint('plan', [cmd, BudgetLimit().model_dump(), plan.summary()])
        preview = self._native('blueprint_preview', **cmd)
        if preview['target_lock_id'] != selection['target'] or preview['revision'] != draft.expected_rev:
            raise conflict()
        effects = BlueprintEffects.model_validate(preview['effects']).model_dump()
        if effects['instances_removed'] and not cmd['undo']:
            plan.blockers.append('destructive_change')
        plan.blockers.extend(preview.get('blockers', []))
        plan.warnings.extend(preview.get('warnings', []))
        report = {'status': 'blocked' if plan.blockers else 'ready', 'revision': draft.expected_rev,
                  'target_lock_id': selection['target'], 'source_lock_id': draft.source_lock_id,
                  'plan_digest': plan_hash, 'result_digest': _verified_digest(preview.get('result_digest')),
                  'effects': effects,
                  **plan.summary()}
        report['report_digest'] = fingerprint('report', report)
        return report, cmd

    def preview(self, body: BlueprintPreview):
        token = self._authority()
        selected = self.auth.verify('selection', body.selection)
        report, _ = self._simulate(body, selected, token)
        if report['status'] == 'ready':
            self.auth.check('author')
            self.auth.check('manage', Credential(**selected['issuer']))
            claims = {key: report[key] for key in ('plan_digest', 'result_digest', 'report_digest')}
            claims.update(selection=fingerprint('proof', body.selection), authority=fingerprint('authority', token))
            report['approval'], report['expires_at'] = self.auth.issue('approval', claims, selected['expires'])
        return report

    def _authenticate(self, body):
        if body.confirm is not True:
            raise unauthorized()
        token = self._authority()
        selected = self.auth.verify('selection', body.selection)
        approved = self.auth.verify('approval', body.approval)
        if (approved['selection'] != fingerprint('proof', body.selection)
                or approved['authority'] != fingerprint('authority', token)):
            raise unauthorized()
        # Expiry and ephemeral proof bytes are not part of durable request identity.
        request = fingerprint('request', [self.auth.instance, body.draft.model_dump(), selected['issuer'],
                                          selected['target'], selected['documents'], approved['issuer'],
                                          approved['authority'], approved['plan_digest'], approved['result_digest'],
                                          approved['report_digest']])
        return token, selected, approved, request

    def _receipt(self, draft, selected, approved, request):
        saved = self._native('blueprint_receipt', request_id=draft.request_id)
        if not saved:
            return None
        if not hmac.compare_digest(saved['request_digest'], request):
            raise _collision()
        if (saved['branch'], saved['source_lock_id'], saved['target_lock_id'], saved['report_digest']) != (
                draft.branch, draft.source_lock_id, selected['target'], approved['report_digest']):
            raise MeanwhileError(ErrorCode.STORAGE_CORRUPT, 'invalid blueprint receipt')
        return self._commit_result(draft, saved['revision'], selected, approved, True)

    @staticmethod
    def _commit_result(draft, revision, selected, approved, replayed):
        return {'status': 'committed', 'branch': draft.branch, 'revision': revision,
                'request_id': draft.request_id, 'source_lock_id': draft.source_lock_id,
                'target_lock_id': selected['target'], 'report_digest': approved['report_digest'], 'replayed': replayed}

    def replay(self, body: BlueprintApply):
        _, selected, approved, request = self._authenticate(body)
        return self._receipt(body.draft, selected, approved, request)

    def apply(self, body: BlueprintApply):
        """Called only within the owner's WorkspaceUnitOfWork writer reservation."""
        start = monotonic()
        try:
            # Offline hosts can wait for another process between initial lookup and reservation.
            if not hmac.compare_digest(self.auth.key, self.host.approval_key(self.key)):
                raise unauthorized()
            token, selected, approved, request = self._authenticate(body)
            if result := self._receipt(body.draft, selected, approved, request):
                return result
            self.auth.live(selected, approved)
            report, cmd = self._simulate(body, selected, token)
            if report['status'] != 'ready' or any(report[k] != approved[k] for k in (
                    'plan_digest', 'result_digest', 'report_digest')):
                raise conflict()
            self.auth.check('manage', Credential(**selected['issuer']))
            self.auth.check('author')
            self.auth.live(selected, approved)
            cmd.update(request_digest=request, plan_digest=approved['plan_digest'], report_digest=approved['report_digest'],
                       result_digest=approved['result_digest'])
            committed = self._native('blueprint_apply', **cmd)
            return self._commit_result(body.draft, committed['revision'], selected, approved, committed['replayed'])
        finally:
            logging.getLogger(__name__).info('blueprint writer duration %.3fs', monotonic() - start)


def offline_blueprint(host: LocalWorkspaces, unit: WorkspaceUnitOfWork, op: str, key: str, body: dict) -> dict:
    local = Credential('local', 'session', 'local', 1)
    service = BlueprintService(host, key, local, lambda who: who == local)
    try:
        if op == 'blueprint-resolve':
            return service.resolve(BlueprintResolve.model_validate(body).draft)
        if op == 'blueprint-preview':
            return service.preview(BlueprintPreview.model_validate(body))
        if op == 'blueprint-apply':
            req = BlueprintApply.model_validate(body)
            if saved := service.replay(req):
                return saved
            return unit.run(principal=local.user_id, epoch=local.epoch, workspace_id=key, branch=req.draft.branch,
                            topic='workspace.commit', bytes_needed=65536 + len(canonical(body)),
                            commit=lambda: service.apply(req))
        branch = TypeAdapter(Name).validate_python(body.get('branch', 'main'), strict=True)
        if op == 'blueprints' and not body.keys() - {'branch', 'at'}:
            return service.installed(branch, TypeAdapter(U64 | None).validate_python(body.get('at'), strict=True))
        if op == 'blueprint-updates' and not body.keys() - {'branch'}:
            return service.updates(branch)
        if op == 'blueprint-history' and not body.keys() - {'branch', 'cursor', 'limit'}:
            return service.history(**body)
    except ValidationError:
        # Never echo a sensitive request (including failed input) to CLI stderr.
        pass
    raise MeanwhileError(ErrorCode.SCHEMA_INVALID, 'invalid blueprint request')
