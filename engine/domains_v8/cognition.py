"""Pure validator for canonical (already de-aliased) ar/1.0 replies.

Use the qualified contract name from the trusted assembly report, not the
artifact-local cN. Authentication, isolation and delivery belong to the host.
The Journal representation uses basis points; input certainty is a probability.
"""

from decimal import Decimal
from pathlib import Path
import re

from compiler_v8 import canonical


RULES = canonical.loads((Path(__file__).resolve().parents[2] / 'content_v8/human.rules.json').read_bytes())
ENCODING = 'cognition.EncodingResult@1.0.0'
IDENTITY = 'cognition.IdentityResult@1.0.0'
RECONSTRUCTION = 'cognition.ReconstructionResult@1.0.0'
INTERPRETATION = 'cognition.InterpretationResult@1.0.0'


def require(condition):
    if not condition:
        raise ValueError('invalid cognitive evidence or claim')


def text(value):
    require(type(value) is str and 0 < len(value) <= 512 and value.strip())
    return value


def confidence(value):
    if type(value) is str:  # canonical v8 JSON has no fractional number tokens
        require(re.fullmatch(r'0(?:\.[0-9]{1,8})?|1(?:\.0{1,8})?', value))
    else:
        require(type(value) in (int, float) and 0 <= value <= 1)
    # Integer arithmetic, nearest basis point, half up (no float multiplication).
    n, d = Decimal(str(value)).as_integer_ratio()
    return (20000 * n + d) // (2 * d)


def _evidence(payload):
    require(type(payload) is dict and payload.keys() == {'stimuli', 'active_priors'})
    require(len(canonical.canonical_bytes(payload)) <= 8192)
    evidence = {}
    for key in ('stimuli', 'active_priors'):
        require(type(payload[key]) is list)
        for item in payload[key]:
            require(type(item) is dict)
            alias = text(item.get('alias'))
            require(alias not in evidence and len(evidence) < 20)
            # An active prior cannot impersonate a percept, even with a matching type.
            if key == 'active_priors':
                if item.get('type') != 'issue_record':
                    item = {'type': 'prior'}
            else:
                require(text(item.get('type')) != 'issue_record')
            evidence[alias] = item
    return evidence


def _references(refs, table, spec, key):
    expected = spec[key]
    require(type(refs) is list and len(refs) == len(expected))
    found = {}
    for ref in refs:
        require(type(ref) is str and ref in table)
        row = table[ref]
        kind = row['type'] if key == 'evidence' else row['kind']
        require(kind in expected and kind not in found)
        require(all(row.get(k) == v for k, v in spec.get('match', {}).items()))
        found[kind] = ref
    if 'issue_record' in found:
        issue = table[found['issue_record']]
        serial = table[found['serial_reading']].get('serial')
        require(type(serial) is int and serial > 0 and issue.get('serial') == serial)
        require(text(issue.get('name')) == table[found['clothing_report']].get('name'))
    return [found[k] for k in expected]


def reducer(proposal: dict, payload: dict, contract_ref: str) -> dict:
    """Validate the entire proposal or raise ValueError. Never mutate either input."""
    require(type(contract_ref) is str and contract_ref in RULES['contracts'])
    specs = RULES['contracts'][contract_ref]
    evidence = _evidence(payload)
    require(type(proposal) is dict and proposal.keys() == {'claims'})
    claims = proposal['claims']
    require(type(claims) is list and 1 <= len(claims) <= (len(specs) if contract_ref == ENCODING else 1))
    accepted = {}
    for row in claims:
        require(type(row) is dict)
        label, kind = row.get('label'), row.get('kind')
        require(type(label) is str and re.fullmatch('[A-Za-z][A-Za-z0-9_]{0,63}', label))
        require(label not in accepted and label not in evidence)
        require(type(kind) is str and kind in specs and all(c['kind'] != kind for c in accepted.values()))
        spec = specs[kind]
        key = 'premises' if 'premises' in spec else 'evidence'
        fields = {'kind', 'label', 'perceived_source', 'certainty', key}
        if spec.get('text'):
            fields.add('text')
        require(row.keys() == fields)
        source = spec['source']
        require(row['perceived_source'] in spec.get('subjective', [source]))
        refs = _references(row[key], accepted if key == 'premises' else evidence, spec, key)
        claim = dict(label=label, kind=kind, perceived_source=row['perceived_source'],
                     epistemic_source=source, certainty=confidence(row['certainty']))
        claim[key] = refs
        if spec.get('text'):
            claim['text'] = text(row['text'])
        accepted[label] = claim
    result = {'claims': list(accepted.values())}
    require(len(canonical.canonical_bytes(result)) <= 8192)
    return result
