"""Bounded native propagation. The caller supplies one authorized logical view."""

import json

from compiler import canonical


def propagate(graph: dict, seeds: dict, spec: dict, *, batch_hops=None, state=None,
              revision=None, diagnostic=False) -> dict:
    """Only complete results are usable. Private checkpoints bind inputs and revision."""
    from meanwhile_native import query

    request = dict(op='propagate', graph=graph, seeds=seeds, spec=spec, diagnostic=diagnostic)
    for key, value in (('revision', revision), ('batch_hops', batch_hops), ('state', state)):
        if value is not None:
            request[key] = value
    for value in request.values():
        canonical.canonical_bytes(value)
    return json.loads(query(json.dumps(request, ensure_ascii=False, separators=(',', ':'))))
