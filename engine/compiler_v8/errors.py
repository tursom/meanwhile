"""Closed v8-draft diagnostics. Paths are RFC 6901 JSON Pointers."""

from dataclasses import dataclass
from typing import NoReturn


E_INVALID_SCHEMA = 'E_INVALID_SCHEMA'
E_UNRESOLVED_SYMBOL = 'E_UNRESOLVED_SYMBOL'
E_AMBIGUOUS_SYMBOL = 'E_AMBIGUOUS_SYMBOL'
E_CYCLIC_DEPENDENCY = 'E_CYCLIC_DEPENDENCY'
E_TYPE_MISMATCH = 'E_TYPE_MISMATCH'
E_CAPABILITY_UNGRANTED = 'E_CAPABILITY_UNGRANTED'
E_CROSS_SCOPE_DIRECT_REF = 'E_CROSS_SCOPE_DIRECT_REF'
E_INVALID_TRANSFORM_MODE = 'E_INVALID_TRANSFORM_MODE'
E_CONSERVATION_UNDECLARED = 'E_CONSERVATION_UNDECLARED'
E_UNBOUNDED_PROPAGATION = 'E_UNBOUNDED_PROPAGATION'
E_BUDGET_EXCEEDED = 'E_BUDGET_EXCEEDED'
E_ILLEGAL_ISOLATION_DOWNGRADE = 'E_ILLEGAL_ISOLATION_DOWNGRADE'
E_INTEGRITY = 'E_INTEGRITY'

CODES = frozenset(value for key, value in globals().items() if key.startswith('E_'))


@dataclass(frozen=True, order=True)
class Diagnostic:
    stage: str
    path: str
    code: str
    message: str

    def __post_init__(self):
        if self.code not in CODES:
            raise ValueError('unknown v8 diagnostic code')


class VerifierError(ValueError):
    def __init__(self, *diagnostics: Diagnostic):
        self.diagnostics = tuple(sorted(diagnostics))
        first = self.diagnostics[0]
        self.code, self.path = first.code, first.path
        super().__init__(f'{first.code} at {first.path or "<root>"}: {first.message}')


def fail(path: str, code: str, message: str) -> NoReturn:
    raise VerifierError(Diagnostic('verify', path, code, message))


def child(path, key):
    return path + '/' + str(key).replace('~', '~0').replace('/', '~1')
