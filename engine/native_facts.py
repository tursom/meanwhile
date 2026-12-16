"""Request-local input to a trusted turn adapter. Never a player observation log."""

from copy import deepcopy
import json

from observation import local_scene, position
from trial_receipts import Recorder, InconsistentTrial
from worldgraph import WorldGraph


class ScenePoint:
    """Spatial queries at one occurrence. A retained reader cannot inspect later actions."""

    def __init__(self, state):
        self._state = state
        self._world = None
        self._answers = {}

    def close(self):
        self._state = self._world = None

    def generation(self, ref):
        if self._state is None:
            raise RuntimeError('expired occurrence')
        result = self._state['generations'].get(ref)
        self._answers['generation', ref] = result
        return result

    def sound(self, actor, listener):
        """One native sound path, with no implicit network, identity or comprehension grant."""
        result = self._sound(actor, listener)
        self._answers['sound', actor, listener] = deepcopy(result)
        return result

    def _sound(self, actor, listener):
        if self._state is None:
            raise RuntimeError('expired occurrence')
        people = self._state['characters']
        start = position(people[actor])
        end = local_scene(people[listener])
        if start is None or end is None:
            return None
        if self._world is None:
            self._world = WorldGraph._from_validated(self._state)
        path = self._world.path('sound', 'scene:' + start, 'scene:' + end)
        if not path['path']:
            return None
        return {'cost': path['cost'], 'intensity': path['intensity']}


class _Sample:
    """Only answers actually read at this occurrence, never the live world."""
    def __init__(self, answers):
        self.answers = answers

    def generation(self, ref):
        return self.answers['generation', ref]

    def sound(self, actor, listener):
        return deepcopy(self.answers['sound', actor, listener])


class NativeFacts(Recorder):
    """Keep only the installed projector's bounded JSON, separate from public receipts."""

    def __init__(self, project, *, verify=False):
        super().__init__('native-facts/1')
        self._project = project
        self.rows = []
        self._samples = [] if verify else None

    def verify(self):
        from runtime import Conflict
        for answers, kind, value, expected in self._samples:
            point = _Sample(answers)
            try:
                current = self._project(point, kind, deepcopy(value))
                if json.dumps(current, sort_keys=True, allow_nan=False) != expected:
                    raise Conflict('native projection changed')
            except (KeyError, ValueError, TypeError) as error:
                raise Conflict('native projection changed') from error
            finally:
                point.answers = None

    def capture(self, state, kind, key, at, value):
        point = ScenePoint(state)
        try:
            result = self._project(point, kind, deepcopy(value))
        finally:
            point.close()
        if self._samples is not None:
            self._samples.append((point._answers, kind, deepcopy(value), json.dumps(result, sort_keys=True, allow_nan=False)))
        if result is None:
            return
        if type(result) is not dict:
            raise InconsistentTrial('invalid')
        row = dict(kind=kind, id=key, at=at, value=result)
        self.record('native_fact', (kind, key), row)
        self.rows.append(json.loads(json.dumps(row, ensure_ascii=False, allow_nan=False)))

    def settled(self, phase, turn):
        super().settled(phase, turn)
        if phase == 'dispatch':
            self._environment = {key: deepcopy(turn.state['scenes'].get(key, {}).get('environment') or {})
                                 for key, edit in turn.request.changes.get('scenes', {}).items()
                                 if isinstance(edit, dict) and 'environment' in edit}
        if phase != 'apply_edits':
            return
        # Environment edits are one simultaneous patch, after actions and routes.
        for scene, old in sorted(self._environment.items()):
            new = turn.state['scenes'].get(scene, {}).get('environment') or {}
            for field in sorted(old.keys() | new.keys()):
                if old.get(field) != new.get(field):
                    self.capture(turn.state, 'environment', f'{scene}/{field}', turn.state['world']['elapsed_minutes'],
                                 dict(scene=scene, field=field, before=old.get(field), after=new.get(field)))
