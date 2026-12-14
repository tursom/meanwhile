"""Subject-local belief projections. Never look up event facts on a belief read."""

from collections.abc import Mapping
from hashlib import sha256
import json
import re

from overlay import thaw


def check_id(value, field):
    if type(value) is not str or not re.fullmatch(r'[\w][\w.:-]{0,255}', value):
        raise ValueError(f'Invalid {field}')
    return value


class BeliefEngine:
    def add(self, overlay, spec, event, index):
        self.upsert_proposition_and_belief(overlay, event.event_id, spec, index=index)

    def upsert_proposition_and_belief(self, overlay, source_event_id, spec, *, index=0):
        event = overlay.get('causal/events/' + check_id(source_event_id, 'source_event_id'))
        if event is None:
            raise ValueError('Missing belief source')
        subject = check_id(spec.get('subject'), 'subject')
        proposition = spec.get('proposition')
        if isinstance(proposition, str):
            if not proposition.strip():
                raise ValueError('Empty proposition')
        elif not isinstance(proposition, Mapping) or not proposition:
            raise ValueError('Missing or invalid proposition')
        if 'confidence' in spec:
            confidence = spec['confidence']
            if type(confidence) not in (int, float) or not 0 <= confidence <= 1:
                raise ValueError('Invalid belief confidence')
        if spec.keys() - {'type', 'subject', 'proposition', 'confidence', 'source', 'mode', 'status', 'attitude'}:
            raise ValueError('Unknown belief field')
        for field in ('source', 'mode', 'status', 'attitude'):
            if field in spec and (not isinstance(spec[field], str) or not spec[field].strip()):
                raise ValueError(f'Invalid belief {field}')

        pid = sha256(json.dumps(thaw(proposition), sort_keys=True).encode()).hexdigest()
        overlay.put('propositions/' + pid, proposition)
        key = f'beliefs/{subject}/{source_event_id}/{index}'
        record = {**spec, 'source_event_id': source_event_id, 'valid_time': event['valid_time'],
                  'recorded_at': event['recorded_at'], 'index': index}
        overlay.put(key, record)
        path = f'@belief/{subject}/{pid}'
        prior = overlay.get(path)
        if prior is None or self._order(overlay.get(prior)) <= self._order(record):
            overlay.put(path, key)

    @staticmethod
    def _order(record):
        return record['valid_time'], record['recorded_at'], record['source_event_id'], record['index']

    def for_subject(self, overlay, subject):
        check_id(subject, 'subject')
        records = (thaw(overlay.get(key)) for _, key in overlay.scan_prefix(f'@belief/{subject}/'))
        return sorted(records, key=self._order)
