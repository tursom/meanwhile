import json
from copy import deepcopy
from pathlib import Path
import unittest
from unittest.mock import patch

from jsonschema import Draft202012Validator

from contracts import Contracts, RULES, source_digest
from state import advance, initial, normalize


def turn(anna, **extra):
    return {'input': '测试', 'narration': '测试', 'minutes': 1,
            'changes': {'characters': {'anna': anna}, **extra}}


class NativeContractTest(unittest.TestCase):
    def test_canonical_catalogue(self):
        raw = RULES.catalogue.model_dump(mode='json')
        self.assertEqual(set(raw), {'version', 'types'})
        self.assertEqual(raw['version'], 6)
        self.assertEqual(RULES.namespaces.keys(), raw['types'].keys())
        for name, namespace in [('Count', 'std'), ('Body', 'biology'), ('Affection', 'social'), ('Snapshot', 'core')]:
            self.assertEqual(RULES.namespaces[name], namespace)
        copy = Contracts(json.loads(json.dumps(raw, sort_keys=True)))
        self.assertEqual(copy.digest, RULES.digest)
        self.assertEqual(copy.types['Affection'].thresholds[150], '满值')
        raw['types']['Affection']['thresholds']['150'] = '最高'
        self.assertNotEqual(Contracts(raw).digest, RULES.digest)
        with self.assertRaises(ValueError):
            Contracts(json.dumps(raw).encode())
        with self.assertRaises(ValueError):
            Contracts({**raw, 'version': 5})

    def test_source_digest_tracks_disk_not_loaded_definitions(self):
        loaded = RULES.source_digest
        self.assertEqual(source_digest(), loaded)
        read = Path.read_bytes
        for name in ('contracts.py', 'property_types.py', 'properties.py', 'worldgraph.py',
                     'type_modules.py', 'values.py', 'biology.py'):
            def changed(path):
                return read(path) + (b'\n' if path.name == name else b'')
            with self.subTest(name=name), patch.object(Path, 'read_bytes', changed):
                self.assertNotEqual(source_digest(), loaded)
                self.assertEqual(RULES.source_digest, loaded)

    def test_registry_operations(self):
        request = {'input': '测试', 'narration': '测试', 'minutes': 1, 'payments': [], 'changes': {}}
        for field in ('definitions', 'components'):
            self.assertTrue(RULES.snapshot.model_fields[field].is_required())
            with self.assertRaises(ValueError):
                RULES.turn.model_validate({**request, 'changes': {field: {}}})
            for model in (RULES.turn, RULES.record):
                self.assertEqual(getattr(model.model_validate(request), field), {})
                data = {'key': [None, 1, True, {'text': '内容'}]}
                saved = model.model_validate({**request, field: data})
                self.assertEqual(saved.model_dump(mode='json')[field], data)
                for bad in (None, [], {'key': object()}):
                    with self.assertRaises(ValueError):
                        model.model_validate({**request, field: bad})

    def test_extension_values(self):
        for spec, good, bad in [({'type': 'Resource', 'capacity': 5}, 5, 6),
                                ({'type': 'Bounded', 'min': -2, 'max': 2}, -2, -3),
                                ({'type': 'Percentage'}, 100, 101),
                                ({'type': 'Enum', 'values': ['a', 'b']}, 'a', 'c'),
                                ({'type': 'Integer'}, 1, True)]:
            entry = dict(spec, label='测试', value=good)
            request = turn({'extensions': {'sample': entry}})
            with self.subTest(spec=spec):
                RULES.turn.model_validate(request)
                entry['value'] = bad
                with self.assertRaises(ValueError):
                    RULES.turn.model_validate(request)


class ContractTest(unittest.TestCase):
    def setUp(self):
        self.start = initial('初遇')

    def test_unified_profiles_and_control(self):
        self.assertNotIn('player_card', self.start)
        for person in self.start['characters'].values():
            self.assertNotIn('controller', person['profile'])
        for key, value in [('controlled_id', 'missing'), ('schema_version', 3)]:
            with self.assertRaises(ValueError):
                normalize({**self.start, key: value})
        broken = deepcopy(self.start)
        broken['characters']['anna']['profile']['identity']['age_years'] = '19'
        with self.assertRaises(ValueError):
            normalize(broken)

    def test_schemas(self):
        for name, value in [('turn', turn({'body': {'stamina': {'current': {'increase': 3}}}})),
                            ('snapshot', self.start)]:
            schema = json.loads(json.dumps(RULES.schema(name)))
            Draft202012Validator.check_schema(schema)
            Draft202012Validator(schema).validate(value)
        self.assertFalse(Draft202012Validator(RULES.schema('turn')).is_valid(turn({'cash': 88})))

    def test_optional_components_and_required_registry(self):
        data = deepcopy(self.start)
        person = data['characters']['anna']
        del person['body'], person['mind'], data['relationships']['anna->tursom']['affection']
        result = RULES.snapshot.model_validate(data)
        self.assertIsNone(result.characters['anna'].body)
        self.assertIsNone(result.characters['anna'].mind)
        self.assertIsNone(result.relationships['anna->tursom'].affection)
        for field in ('definitions', 'components'):
            with self.assertRaises(ValueError):
                RULES.snapshot.model_validate({k: v for k, v in data.items() if k != field})

    def test_constraints(self):
        for bad in [
            {'body': {'satiety': True}}, {'body': {'satiety': 1.0}}, {'mind': {'mood': '10'}},
            {'body': {'stamina': True}}, {'body': {'stamina': {'capacity': 59}}},
            {'body': {'stamina': {'current': {'increase': 41}}}}, {'body': {'satiety': {'decrease': 46}}},
            {'mind': {'stress': {'increase': 1}}}, {'mind': {'stress': 101}}, {'cash': 1},
            {'posture': 'invalid'}, {'body': {'height': '148.55'}}, {'body': {'weight': '-1'}},
            {'body': {'unknown': 'test'}}, {'gaze': 'not_a_person'}, {'hands': {'left': 'tursom'}},
            {'inventory': ['suitcase']}, {'inventory': ['missing']}, {'hands': {'left': 'suitcase'}},
            {'hands': {'left': 'cigarette', 'right': 'cigarette'}}, {'gaze_scene': '窗外'},
        ]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                advance(self.start, turn(bad))
        for value in (-151, 151, False, 1.5):
            with self.assertRaises(ValueError):
                advance(self.start, turn({}, relationships={'anna->tursom': {'affection': value}}))

    def test_reference_and_delta(self):
        request = turn({'posture': 'standing', 'gaze': None, 'gaze_scene': '窗外',
                        'inventory': ['cigarette', 'polar_bear_doll', 'book'], 'hands': {'right': 'book'},
                        'body': {'stamina': {'current': {'decrease': 5}}, 'height': '148.5'}},
                       items={'book': {'name': '书'}}, relationships={'anna->tursom': {'affection': {'increase': 3}}})
        state = advance(self.start, request)
        self.assertEqual(state['characters']['anna']['body']['stamina'], {'current': 55, 'capacity': 100})
        self.assertEqual(state['relationships']['anna->tursom']['affection'], 1)
        self.assertEqual(state['turn']['changes'], request['changes'])
        self.assertEqual(normalize(state), state)
        self.assertEqual(self.start, initial('初遇'))

    def test_extension(self):
        config = RULES.catalogue.model_dump(mode='json')
        config['types']['Focus'] = {'type': 'Bounded', 'min': 0, 'max': 10, 'operations': ['set', 'decrease']}
        config['types']['Effects'] = {'type': 'Flags', 'values': ['cold', 'sleepy']}
        config['types']['Mind']['fields'].update(focus='Optional<Focus>', effects='Optional<Effects>')
        contract = Contracts(config)
        from projection import panel
        with patch('state.RULES', contract), patch('properties.RULES', contract):
            state = advance(normalize(self.start), turn({'mind': {'focus': 8, 'effects': ['cold']}}))
            rows = {r['key']: r['value'] for r in panel(state, observer='anna', brief=True)}
            self.assertEqual(rows['mind.focus'], '8/10')
            for bad in [{'focus': 11}, {'focus': {'increase': 1}}, {'effects': ['cold', 'cold']}]:
                with self.assertRaises(ValueError):
                    advance(state, turn({'mind': bad}))

    def test_runtime_extensions(self):
        edit = turn({'extensions': {
            'queue_number': {'type': 'Integer', 'label': '排号', 'value': 12},
            'ticket': {'type': 'ItemRef', 'label': '票据', 'value': 'receipt'},
        }}, world={'extensions': {'curfew': {'type': 'Boolean', 'label': '已闭馆', 'value': False}}},
            items={'receipt': {'name': '回执', 'extensions': {
                'ink': {'type': 'Enum', 'label': '字迹', 'values': ['清晰', '模糊'], 'value': '清晰'},
                'issuer': {'type': 'CharacterRef', 'label': '开具人', 'value': 'anna'}}}},
            relationships={'anna->tursom': {'extensions': {
                'code_word': {'type': 'Text', 'label': '暗号', 'value': '红茶'}}}})
        Draft202012Validator(RULES.schema('turn')).validate(edit)
        saved = advance(self.start, edit)
        Draft202012Validator(RULES.schema('snapshot')).validate(saved)
        self.assertEqual(saved['turn']['changes'], edit['changes'])
        updated = advance(saved, turn({'extensions': {'queue_number': {'increase': 2}, 'ticket': None}},
                                     world={'extensions': {'curfew': {'value': True}}}))
        self.assertEqual(updated['characters']['anna']['extensions']['queue_number']['value'], 14)
        self.assertNotIn('ticket', updated['characters']['anna']['extensions'])
        self.assertTrue(updated['world']['extensions']['curfew']['value'])
        self.assertEqual(saved['characters']['anna']['extensions']['queue_number']['value'], 12)
        self.assertEqual(normalize(updated), updated)
        with self.assertRaises(ValueError):
            advance(saved, turn({}, items={'receipt': {'extensions': {'ink': {'value': '错误枚举'}}}}))

    def test_intimacy_extensions(self):
        saved = advance(self.start, turn({'intimacy': {'extensions': {
            'organ_thigh': {'type': 'Text', 'label': '腿缝', 'value': '怕痒', 'remaining_minutes': 5}}}}))
        intimacy = saved['characters']['anna']['intimacy']
        self.assertEqual(intimacy['extensions']['organ_thigh']['label'], '腿缝')
        self.assertEqual(normalize(saved), saved)
        with self.assertRaises(ValueError):
            advance(self.start, turn({'intimacy': {'extensions':
                                                   {'tension': {'type': 'Text', 'label': 'x', 'value': 'y'}}}}))

    def test_runtime_extension_guards(self):
        definition = {'type': 'Bounded', 'label': '专注', 'min': 0, 'max': 5, 'value': 4}
        saved = advance(self.start, turn({'extensions': {'focus': definition}}))
        for bad in [
            {'cash': definition}, {'body.stamina': definition}, {'focus': dict(definition, max=50)},
            {'focus': {'increase': 2}}, {'focus': {'value': True}}, {'focus': {'value': '3'}},
            {'unknown': {'value': 2}}, {'other': dict(definition, remaining_minutes=0)},
            {'ticket': {'type': 'ItemRef', 'label': '票', 'value': 'missing'}},
            {'unknown': {'type': 'Script', 'label': 'x', 'value': 'x'}},
        ]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                advance(saved, turn({'extensions': bad}))

if __name__ == '__main__':
    unittest.main()
