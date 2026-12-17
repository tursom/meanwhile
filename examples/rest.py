"""Run .venv/bin/python examples/rest.py to emit the v2 rest package.

The host sends Elapse once per selected actor when its clock advances.
Only a lying actor recovers stamina, at two points per minute up to capacity.
"""
import json

from meanwhile.contracts.packaging import PACKAGE_FORMAT, parse_manifest, serialize
from meanwhile.sdk import Blueprint, field, statement


rules = Blueprint('demo', 2)
rules.component('Body', target='node', fields={
    'posture': field('str'), 'stamina': field('int', min=0), 'capacity': field('int', min=1),
})
rules.action('Init', required_perm='author',
             params={'actor': 'ref(node)', 'posture': 'str', 'stamina': 'int', 'capacity': 'int'},
             guards=['not has(actor, Body)', 'capacity > 0 and stamina >= 0 and stamina <= capacity'],
             body=[statement('patch', target='actor', component='Body', fields={
                 'posture': 'posture', 'stamina': 'stamina', 'capacity': 'capacity'})])
elapsed = {'actor': 'ref(node)', 'minutes': 'int'}
rules.occurrence('TimeElapsed', elapsed)
rules.action('Elapse', required_perm='system_sync', params=elapsed,
             guards=['has(actor, Body) and minutes >= 0'],
             body=[statement('emit', occurrence='TimeElapsed', fields={'actor': 'actor', 'minutes': 'minutes'})])
rules.reaction('TimeElapsed', where="get(event.actor, Body.posture) == 'lying'", body=[
    statement('set_field', target='event.actor', component='Body', field='stamina',
              value='min_non_null(get(event.actor, Body.capacity), get(event.actor, Body.stamina) + event.minutes * 2)'),
])
rules.query('Status', params={'actor': 'ref(node)'}, body=[
    statement('project', where='has(actor, Body)', fields={'stamina': 'get(actor, Body.stamina)'}),
])


def package():
    rules.compile()
    return parse_manifest(serialize({
        'format': PACKAGE_FORMAT, 'package_id': '53870ef2-8ac5-5efd-a1c4-507cbe7aea8a',
        'id': 'demo', 'version': '2.0.0', 'requires': {}, 'resources': [{
            'id': 'demo.Blueprint', 'resource_id': '1797964d-a284-55a4-8385-0680c0fdd280',
            'resource_version': '2.0.0', 'type': 'core.Blueprint', 'data': rules.document(),
        }],
    }))


if __name__ == '__main__':
    print(json.dumps(package(), ensure_ascii=False, indent=2))
