"""Zero-minute operations for a trusted local Story. Only _manage publishes.

Approval binds a reviewed change, not the identity or consent of a human. The
caller must obtain confirmation before calling author_apply with that receipt.
"""
from hashlib import sha256
import json
from types import SimpleNamespace

from meanwhile_native import ConflictError

import authoring
import author_types
from state import require, switch_control
import visits


def _unbound(private):
    # Includes native_turn_v1 metadata. Never interpret a missing program or a
    # partial export as permission to manage a formally bound world locally.
    require(not any(key.startswith('scope/program/') for key in private),
            'This world requires a dedicated execution host')


def _finish(before, private, after, result):
    # Management can cancel but never schedule tasks. Keep the original sequence
    # numbers of survivors and leave all actor-local experience records alone.
    if before['pending'] != after['pending']:
        private = {k: v for k, v in private.items()
                   if not k.startswith('@due/') or v in after['pending']}
    return after, private, result


def _diff(before, after, path=()):
    """Typed, unambiguous paths; omit the previous turn's narration and input."""
    for key in sorted(before.keys() | after.keys()):
        if not path and key == 'turn':
            continue
        slot = (*path, key)
        if key not in before:
            yield dict(path=slot, after=after[key])
        elif key not in after:
            yield dict(path=slot, before=before[key])
        elif isinstance(before[key], dict) and isinstance(after[key], dict):
            yield from _diff(before[key], after[key], slot)
        elif type(before[key]) is not type(after[key]) or before[key] != after[key]:
            yield dict(path=slot, before=before[key], after=after[key])


class Management:
    def author_preview(self, draft, *, branch, expected, request_id):
        return self._author(draft, branch, expected, request_id, preview=True)

    def author_apply(self, draft, *, version, approval, branch, expected, request_id):
        return self._author(draft, branch, expected, request_id, preview=False,
                            version=version, approval=approval)

    def _author(self, draft, branch, expected, request_id, *, preview, version=None, approval=None):
        require(isinstance(draft, dict), 'Expected an author draft')

        def apply(before, private):
            _unbound(private)
            token = self.version(branch)
            info = self.catalog(branch)
            if info['branches'].get(branch) != expected or (not preview and version != token):
                raise ConflictError('Author target changed; preview again')
            after = authoring.apply(before, draft)
            changes = list(_diff(before, after))
            review = ['native.author/1', info['save_id'], branch, expected, token, draft, changes]
            digest = sha256(json.dumps(review, sort_keys=True, allow_nan=False,
                                       separators=(',', ':')).encode()).hexdigest()
            if not preview and (type(approval) is not str or approval != digest):
                raise ConflictError('Author approval mismatch; preview and confirm again')
            result = dict(applied=not preview, intent=draft['intent'], changes=changes,
                          save_id=info['save_id'], base=expected)
            if preview:
                result.update(version=token, approval=digest)
            if installed := author_types.added(before, after):
                result['installed_types'] = installed
            return _finish(before, private, after, result)

        payload = dict(draft=draft, version=version, approval=approval)
        return self._manage('author.preview' if preview else 'author.apply', payload,
                            branch=branch, expected=expected, request_id=request_id, preview=preview, apply=apply)

    def author_history(self, *, branch, limit=20):
        require(type(limit) is int and 1 <= limit <= 100, 'Expected 1 to 100 entries')
        node = self.catalog(branch)['branches'][branch]['head']
        history = []
        while node is not None and len(history) < limit:
            record = self._call('read', node=node, section='record')
            if self.read(node, 'turn', 'input') == '[创世设定]':
                draft = self.read(node, 'turn', 'changes').get('author')
                if draft:
                    history.append(dict(node=node, step=record['step'], **draft))
            node = record['parent']
        return history

    def control(self, who, *, branch, expected, request_id, preview=False):
        def apply(before, private):
            _unbound(private)
            after = switch_control(before, who)
            return _finish(before, private, after, dict(controlled_id=who))

        return self._manage('control', dict(who=who), branch=branch, expected=expected,
                            request_id=request_id, preview=preview, apply=apply)

    def visit(self, source, who, *, alias, source_node, branch, expected, request_id,
              mode='guest', memories=False, relationship=False, items=(), preview=False):
        """Invite from one immutable node of another open Story, never a path."""
        require(isinstance(source, Management), 'Expected an open native Story')
        require(getattr(source, 'binding', None) is None, 'This world requires a dedicated execution host')
        require(type(source_node) is int and source_node >= 0, 'Invalid source node')
        require(isinstance(who, str) and isinstance(alias, str) and mode in ('guest', 'travel'),
                'Invalid visitor or mode')
        require(type(memories) is bool and type(relationship) is bool, 'Expected explicit boolean options')
        require(isinstance(items, (list, tuple)) and all(isinstance(key, str) for key in items),
                'Expected a list of item IDs')
        source_id = source.catalog()['save_id']
        require(source_id != self.catalog(branch)['save_id'], 'Visits require a different save')
        args = SimpleNamespace(source=source_id, who=who, alias=alias, mode=mode, memories=memories,
                               relationship=relationship, item=list(items))

        def apply(before, private):
            _unbound(private)
            _unbound(source._call('read', node=source_node, section='private'))
            origin = source.read(source_node)
            # visits.arrive also accepts legacy omniscient memory summaries.
            # Never transfer those, even on an explicit request for memories.
            origin['memory'] = dict(long_term=None, recent=None)
            after = visits.arrive(before, origin, source_node, args)
            if memories:
                personal = source.memories(source_node, who, limit=100)
                after['visitors'][alias]['memories'].extend(row['summary'] for row in personal)
            return _finish(before, private, after, dict(alias=alias, mode=mode))

        return self._manage('visit', dict(source_node=source_node, **vars(args)), branch=branch,
                            expected=expected, request_id=request_id, preview=preview, apply=apply)

    def depart(self, alias, *, branch, expected, request_id, preview=False):
        def apply(before, private):
            _unbound(private)
            after = visits.depart(before, alias)
            return _finish(before, private, after, dict(alias=alias))

        return self._manage('depart', dict(alias=alias), branch=branch, expected=expected,
                            request_id=request_id, preview=preview, apply=apply)
