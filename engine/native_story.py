"""Trusted offline story host for the Rust WorldStore. Never an HTTP payload adapter.

The host supplies story policies and projections. Rust owns the immutable
baseline, change detection, transaction and durable request receipt.
"""
import argparse
from contextlib import closing, nullcontext
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import sys
import uuid

import meanwhile_native
from meanwhile_native import ConflictError, World
from domains.cognition import RULES
from native_management import Management
import native_simulation
from runtime import game
import state
import views


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':'), sort_keys=True)


def _version(save_id, branch, position):
    return sha256(_json(['native/1', save_id, branch, position]).encode()).hexdigest()[:16]


class _Experience:
    def __init__(self, facts, records):
        self.hot = facts
        self.now = facts['world']['elapsed_minutes']
        self.records = records

    def get(self, key):
        if key.startswith('characters/'):
            return self.hot['characters'].get(key.split('/', 1)[1])
        return self.records.get(key)

    def items(self, prefix, reverse=False):
        for key in sorted(self.records, reverse=reverse):
            if key.startswith(prefix):
                yield key, self.records[key]


class Story(Management):
    """One local trusted owner. Raw views and edits are never player input."""

    def __init__(self, path=None, *, create=False, binding=None, mode=None, backend='sqlite'):
        if backend == 'sqlite':
            self._world = World(path, create=create, mode=mode)
        elif mode is not None or path is None:
            raise ValueError('LSM requires an exclusive local directory without a slot mode')
        elif not hasattr(World, 'lsm'):
            raise ValueError('Rebuild meanwhile_native with --features python,lsm')
        else:
            self._world = World.lsm(path, backend, create=create)
        self.binding = binding

    def close(self):
        self._world.close()

    def _call(self, op, **fields):
        result = json.loads(self._world.execute(_json(dict(op=op, **fields))))
        # The patch applier and scheduler also read leases and retry receipts
        # directly, without going through _begin. Authorize the actual node.
        if op == 'private_batch' and any(k.startswith(('@subjective/', '@cognition/')) for k in fields['keys']):
            self._check_cognition(fields['node'])
        elif op == 'lookup_receipt' and result is not None and 'node' in result:
            self._check_cognition(result['node'], receipt=True)
        return result

    def _check_cognition(self, node, *, receipt=False):
        import native_scopes
        meta = self._call('private_batch', node=node, keys=[native_scopes.META]).get(native_scopes.META)
        if meta is None and self.binding is None:
            return
        if receipt and not ((meta or {}).get('bindings', {}).get('causal_prefix') or native_scopes.mixed(self.binding)):
            return  # Legacy hosts have their own receipt adapter.
        if not meta or not native_scopes.mixed(self.binding):
            raise PermissionError('mixed story binding required')
        # Keep paged subjective reads local. The unrelated observation archive
        # is not needed to verify an immutable program frame.
        keys = [native_scopes.META, native_scopes.ARTIFACT, native_scopes.EXEC]
        keys.extend(native_scopes.CONTENT + scope['id'] for scope in meta['scopes'])
        records = self._call('private_batch', node=node, keys=keys)
        with native_scopes.replay_guard(self.binding, records, save_id=self.catalog()['save_id'], cognition=True):
            pass

    def info(self):
        return self._call('info')

    def catalog(self, branch=None, *, tag=None):
        """Read one branch (active by default), an optional tag and total counts."""
        if getattr(meanwhile_native, 'SPLIT_REFS', False):
            return self._call('catalog', branch=branch, tag=tag)
        info = self.info()
        branches, tags = info['branches'], info['tags']
        if branch is None:
            branch = info['active']
        return dict(info, branch_count=len(branches), tag_count=len(tags),
                    branches={branch: branches[branch]} if branch in branches else {},
                    tags={tag: tags[tag]} if tag is not None and tag in tags else {})

    def _write_ref(self, op, **fields):
        """Discard the reply. Select the wire format before issuing the write once."""
        if getattr(meanwhile_native, 'SPLIT_REFS', False):
            fields['compact'] = True
        self._call(op, **fields)

    def version(self, branch='main'):
        info = self.catalog(branch)
        return _version(info['save_id'], branch, info['branches'][branch])

    def start(self, *, indexed_recall=False, layered_recall=False, local_matters=False, **options):
        return self.start_facts(state.initial(**options), indexed_recall=indexed_recall,
                                layered_recall=layered_recall, local_matters=local_matters)

    def start_facts(self, facts, *, indexed_recall=False, layered_recall=False, local_matters=False):
        if any(type(flag) is not bool for flag in (indexed_recall, layered_recall, local_matters)):
            raise ValueError('recall options must be boolean')
        save_id = uuid.uuid4().hex
        manifest = game.INDEXED_FORMAT if indexed_recall else game.FORMAT
        records = {game.MANIFEST: manifest, '$serial': 0, **native_simulation.initialize(facts)}
        if layered_recall or local_matters:
            from domains import retained
            records[game.MANIFEST] = retained.MATTERS_FORMAT if local_matters else retained.FORMAT
            records[retained.POLICY] = retained.policy()
        for key, event in facts['graph']['events'].items():
            seq = records['$serial']
            records['events/' + key] = [seq, event]
            records[f'@order/{seq:020}'] = key
            game.capture(records, facts, key, seq, event)
            records['$serial'] += 1
        for task in facts['pending']:
            due = str(task['due'])
            seq = records['$serial']
            records[f'@due/{len(due):05}/{due}/{seq:020}'] = task
            records['$serial'] += 1
        if self.binding is not None:
            import native_scopes
            native_scopes.initialize(self.binding, facts, records, save_id)
        from timeline import excerpt
        return self._call('start', save_id=save_id, state=facts, private=records,
                          summary={'step': 0, 'story': facts['story_id'], 'timeline': excerpt(facts)})

    def fork(self, name, node):
        return self._call('fork', name=name, node=node)

    def undo(self, branch, expected):
        return self._call('undo', branch=branch, expected=expected)

    def read(self, node, *path):
        return self._call('read', node=node, path=path)

    def memories(self, node, who, limit=5):
        from timeline import local_reader
        return local_reader(self, node).memories(who, limit)

    def _local_play(self, kind, payload):
        # These host-side operations require private reads outside the journal.
        return (kind == 'play' and self.binding is None and 'simulation' not in payload
                and 'protocol' not in payload and payload.keys() != {'input', 'minutes'}
                and not (isinstance(payload.get('graph'), dict) and payload['graph'].get('recall')))

    def _begin(self, kind, payload, branch, expected, request_id):
        local = self._local_play(kind, payload)
        candidate = self._world.begin(_json(dict(kind=kind, payload=payload, branch=branch,
                                                  expected=expected, request_id=request_id)), local_private=local)
        frame = json.loads(candidate.inputs())
        if not frame['replayed'] and frame['private'].get(game.MANIFEST) not in game.READABLE_FORMATS:
            raise ValueError('Invalid world scope manifest')
        if not frame['replayed'] and frame['private'][game.MANIFEST] in game.retained.FORMATS:
            game.retained.check_policy(frame['private'])
        return candidate, self._authorize_replay(frame)

    def _authorize_replay(self, frame):
        if frame['replayed']:
            records = self._call('read', node=frame['result']['node'], section='private')
            if self.binding is not None or any(k.startswith('scope/program/') for k in records):
                import native_scopes
                with native_scopes.replay_guard(self.binding, records, save_id=self.catalog()['save_id']):
                    return frame
        return frame

    def _settle(self, candidate, outcome, preview):
        return json.loads(self._world.settle(candidate, outcome, preview))

    def _finish(self, candidate, after, private, result, preview, guard=nullcontext, journal=None,
                validate_prefix=None):
        from timeline import excerpt
        summary = dict(step=after['step'], minutes=after['turn']['minutes'])
        if 'input' in after['turn'] and 'narration' in after['turn']:
            summary['timeline'] = excerpt(after)
        outcome = _json(dict(state=after, private=private, result=result, journal=journal,
                             summary=summary))
        if validate_prefix is None:
            with guard():
                receipt = self._settle(candidate, outcome, preview)
        else:
            # Only delivery, capture verification and publication need the
            # transaction. In particular, never run scope inference here.
            self.begin(write=True)
            try:
                receipt = self._settle(candidate, outcome, preview)
                if not receipt['replayed']:
                    validate_prefix()
                with guard():
                    self.commit()
            finally:
                self.rollback()
        # A concurrent publisher may have won while this candidate was running.
        # Recheck its actual projection, not the losing candidate's grants.
        return self._authorize_replay(receipt)

    def _manage(self, kind, payload, *, branch, expected, request_id, preview, apply):
        candidate, frame = self._begin(kind, payload, branch, expected, request_id)
        if frame['replayed']:
            return frame
        guard = nullcontext
        if self.binding is not None or any(k.startswith('scope/program/') for k in frame['private']):
            if preview or kind not in ('subjective.patch', 'cognition.step', 'cognition.answer'):
                raise ValueError('This world requires a dedicated execution host')
            guard = self._cognition_guard(frame)
        after, records, result = apply(frame['state'], frame['private'])
        return self._finish(candidate, after, records, result, preview, guard)

    def _cognition_guard(self, frame):
        import native_scopes
        binding = self.binding

        def guard():
            if self.binding is not binding:
                raise PermissionError('changed cognition binding')
            return native_scopes.replay_guard(binding, frame['private'], save_id=frame['save_id'], cognition=True)

        with guard():
            pass
        return guard

    def play(self, draft, *, branch, expected, request_id, preview=False, agent_version=None, publish=None,
             matter_evidence=None, cognitive_window=None, validate_prefix=None):
        from runtime.tasks import COGNITION, Blocked

        if type(preview) is not bool:
            raise ValueError('Explicit preview mode required')
        if not isinstance(draft, dict):
            raise ValueError('Expected a turn object')
        if validate_prefix is not None and (not callable(validate_prefix) or not cognitive_window
                                           or cognitive_window['op'] not in ('suspend', 'activity') or publish is not None
                                           or getattr(self, 'in_transaction', True)):
            raise ValueError('requires a dedicated prefix transaction')
        if cognitive_window is not None:
            if preview or matter_evidence is not None:
                raise ValueError('requires a dedicated cognitive commit')
            cognitive_window = deepcopy(cognitive_window)
            draft = deepcopy(draft)
            payload = dict(draft=draft, window=cognitive_window)
            if self.binding is not None and cognitive_window['op'] == 'suspend':
                # Rust compares the published tail to the intent exactly. On
                # retry recover that decision, but bind ALL original choices
                # to the request too, including actions that were dropped.
                payload['tail_digest'] = sha256(_json(cognitive_window['tail']).encode()).hexdigest()
                prior = self._call('lookup_receipt', request_id=request_id, digest=None)
                if prior is not None:
                    from runtime.coordination import find
                    records = self._call('private_batch', node=prior['node'], keys=[COGNITION])
                    saved = find(records.get(COGNITION, {}), cognitive_window['id'])
                    if not saved:
                        raise ConflictError('foreign prefix receipt')
                    cognitive_window['tail'] = saved['tail']
            candidate, frame = self._begin('play.cognition', payload, branch, expected, request_id)
        elif matter_evidence is None:
            candidate, frame = self._begin('play', draft, branch, expected, request_id)
        else:
            # Trusted trial input, included in the intent digest, never in turn history.
            if self.binding is not None or 'protocol' in draft or 'advance' in draft:
                raise ValueError('事项证据仅支持未绑定的普通回合')
            payload = dict(draft=draft, evidence=matter_evidence)
            candidate, frame = self._begin('play.matters', payload, branch, expected, request_id)
        if frame['replayed']:
            return frame
        before, private = frame['state'], frame['private']
        window = private.get(COGNITION, {}).get('window')
        if window and cognitive_window is None:
            raise Blocked('pending cognitive window')
        bound = self.binding is not None or any(k.startswith('scope/program/') for k in private)
        version = agent_version or _version(frame['save_id'], branch, expected)
        witnesses = None
        if matter_evidence is not None:
            if private[game.MANIFEST] != game.retained.MATTERS_FORMAT or any(k.startswith('scope/program/') for k in private):
                raise ValueError('事项证据需要未绑定的事项试用档')
            witnesses = game.retained.MatterWitnesses(matter_evidence)

        def settle(turn, recorder=None):
            return native_simulation.settle(before, private, turn, head=expected['head'],
                                            next_id=frame['next'], version=version,
                                            preview=preview, recorder=recorder)

        guard = nullcontext
        try:
            if bound and cognitive_window is not None and cognitive_window['op'] == 'resume':
                import native_scopes
                guard = self._cognition_guard(frame)
                native_scopes.check_resume(window, cognitive_window, draft, expected, before, branch, request_id)
                settled, edits, report = settle(draft)
                if any(k.startswith(native_scopes.PREFIX) for k in edits):
                    raise PermissionError('unexpected scope edits on resume')
            elif bound:
                import native_scopes
                if cognitive_window is not None:
                    if (window or cognitive_window['op'] != 'suspend' or not native_scopes.mixed(self.binding)
                            or validate_prefix is None or request_id != cognitive_window['id']):
                        raise PermissionError('mixed prefix required')
                settled, edits, report, guard = native_scopes.run(
                    self.binding, before, private, draft, branch=branch, expected=expected,
                    save_id=frame['save_id'], preview=preview, settle=settle, prefix=cognitive_window)
                if (cognitive_window is not None and
                        sha256(_json(cognitive_window['tail']).encode()).hexdigest() != payload['tail_digest']):
                    # Rebind the native CAS only, never settle or prepare twice.
                    candidate, final = self._begin('play.cognition', payload, branch, expected, request_id)
                    if final['replayed']:
                        return final
                    if final['save_id'] != frame['save_id'] or final['next'] != frame['next']:
                        raise ConflictError('stale prefix candidate')
            else:
                settled, edits, report = settle(draft, recorder=witnesses)
        except native_simulation.PreviewOnly as probe:
            if not preview:
                raise ValueError('Preview required') from probe
            return dict(published=False, replayed=False, result=dict(simulation=probe.report))

        after = settled._facts
        updated = private.copy()
        counted = after['tracking']['turn'] > before['tracking']['turn']
        if counted:
            updated.update(game.rehearsal(_Experience(before, private), after))
        if cognitive_window is not None:
            from runtime.cognition_scheduler import stage_window
            updated[COGNITION] = stage_window(private, cognitive_window, settled, frame['next'], report)
        journal = dict(channel=RULES['channels']['core'], events=list(after['graph']['events']),
                       deliveries=[dict(source=dict(action=key), audience=audience)
                                   for key, audience in settled.observations.items()] if counted else [],
                       visual_version=3)
        if witnesses is not None:
            journal['matter_witnesses'] = witnesses.items
        for key, value in edits.items():
            if value is None:
                updated.pop(key, None)
            else:
                updated[key] = value
        result = dict(rendered=views.render_turn(after, report or {}), outcomes=after['turn']['outcomes'])
        if report:
            result['simulation'] = report

        def finish():
            return self._finish(candidate, after, updated, result, preview, guard, journal, validate_prefix)

        return finish() if publish is None else publish(finish)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('path', type=Path)
    parser.add_argument('command', choices=['new', 'info', 'preview', 'commit'])
    parser.add_argument('--backend', choices=['sqlite', 'rocksdb', 'blobdb', 'fjall', 'fjall-blob'],
                        default='sqlite')
    parser.add_argument('--story', default='old-town')
    parser.add_argument('--branch', default='main')
    parser.add_argument('--head', type=int)
    parser.add_argument('--revision', type=int)
    parser.add_argument('--request-id')
    args = parser.parse_args()
    with closing(Story(args.path, create=args.command == 'new', backend=args.backend)) as world:
        if args.command == 'new':
            output = world.start(story_id=args.story)
        elif args.command == 'info':
            output = world.info()
        else:
            if args.head is None or args.revision is None or not args.request_id:
                parser.error('requires --head, --revision, --request-id')
            output = world.play(json.load(sys.stdin), branch=args.branch, request_id=args.request_id,
                                expected=dict(head=args.head, revision=args.revision), preview=args.command == 'preview')
        print(_json(output))


if __name__ == '__main__':
    main()
