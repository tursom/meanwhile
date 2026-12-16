"""Trusted, read-only candidate declarations over one authorized local frame type."""

from dataclasses import dataclass

from . import canonical, expressions, verifier


@dataclass(frozen=True)
class Rule:
    kind: str
    when: object
    score: object
    priority: int
    emit: tuple[str, ...]
    basis: tuple[str, ...]


class CandidatePlan:
    """No selectors, actions or private paths. The domain supplies the complete frame set."""

    def __init__(self, *, slots, rules, max_frames):
        spec = canonical.loads(canonical.canonical_bytes(dict(slots=slots, rules=rules, max_frames=max_frames)))
        if (type(max_frames) is not int or not 1 <= max_frames <= 4096
                or type(rules) is not list or not 1 <= len(rules) <= 32 or len(rules) * max_frames > 4096
                or type(slots) is not list or not 1 <= len(slots) <= 32):
            raise ValueError('invalid candidate plan limits')
        bp = {key: [] for key in verifier.TABLES}
        bp.update(initial=[], slots=spec['slots'])
        self._schema = verifier._Blueprint(bp, '/candidates', None)
        fields = self._schema.slots
        if any(s['kind'] not in ('Boolean', 'Integer', 'FrameText') for s in fields.values()):
            raise ValueError('unsupported candidate field')
        self.max_frames = max_frames

        def compile_expr(source, expected, path):
            ast = expressions.parse(source, slots={k: k for k in fields}, metrics={}, params={}, path=path)
            bound = self._schema._expr(ast, path, set())
            if bound.kind is not expected or bound.rational:
                raise ValueError('invalid candidate expression type')
            return ast

        compiled = {}
        for i, rule in enumerate(spec['rules']):
            path = f'/candidates/rules/{i}'
            verifier._keys(rule, path, 'kind when score priority emit basis')
            kind = verifier._name(rule['kind'], path + '/kind')
            if kind in compiled:
                raise ValueError('duplicate candidate kind')
            for key in ('emit', 'basis'):
                names = rule[key]
                if (type(names) is not list or not all(type(name) is str and name in fields for name in names)
                        or len(set(names)) != len(names)):
                    raise ValueError('invalid candidate output fields')
            if 'kind' in rule['emit']:
                raise ValueError('reserved candidate field')
            compiled[kind] = Rule(kind, compile_expr(rule['when'], bool, path + '/when'),
                                  compile_expr(rule['score'], int, path + '/score'),
                                  verifier._int(rule['priority'], path + '/priority'),
                                  tuple(rule['emit']), tuple(rule['basis']))
        self.rules = tuple(compiled.values())

    def validate(self, frames):
        if type(frames) is not list or len(frames) > self.max_frames:
            raise ValueError('candidate frame budget exceeded')
        canonical.canonical_bytes(frames)
        for i, frame in enumerate(frames):
            if type(frame) is not dict or frame.keys() != self._schema.slots.keys():
                raise ValueError('incomplete or unexpected candidate fields')
            self._schema._check_initial([dict(id=k, value=v) for k, v in frame.items()], f'/frames/{i}')
