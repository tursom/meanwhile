import json
from copy import deepcopy
from pathlib import Path
import unittest
from unittest.mock import patch

from jsonschema import Draft202012Validator
from pydantic import TypeAdapter

import creation
import setting
from contracts import Contracts, Extensions, RegisteredExtension, default_rules, source_digest
from state import advance, initial, normalize


RULES = default_rules()


def turn(anna, **extra):
    return {'input': '测试', 'narration': '测试', 'minutes': 1,
            'changes': {'characters': {'anna': anna}, **extra}}


class NativeContractTest(unittest.TestCase):
    def test_canonical_catalogue(self):
        raw = RULES.catalogue.model_dump(mode='json')
        self.assertEqual(set(raw), {'version', 'types', 'properties'})
        self.assertEqual(raw['version'], 14)
        self.assertIs(RULES.types, RULES.catalogue.types)
        self.assertFalse(hasattr(RULES, 'namespaces'))
        self.assertEqual({key.split('.')[0] for key in raw['types']},
                         {'core', 'std', 'biology', 'psychology', 'social', 'spatial'})
        self.assertEqual(RULES.types['core.Character'].fields['body'], 'biology.Body')
        self.assertEqual(RULES.types['core.Snapshot'].fields['scenes'], 'Map<core.Text,spatial.Scene>')
        self.assertIs(RULES.resolve('core.Snapshot'), RULES.snapshot)
        self.assertIn('profile', RULES.resolve('core.Character').model_fields)
        copy = Contracts(json.loads(json.dumps(raw, sort_keys=True)))
        self.assertEqual(copy.digest, RULES.digest)
        self.assertEqual(copy.types['social.Affection'].thresholds[100], '满值')
        raw['types']['social.Affection']['thresholds']['100'] = '最高'
        self.assertNotEqual(Contracts(raw).digest, RULES.digest)
        with self.assertRaises(ValueError):
            Contracts(json.dumps(raw).encode())
        for version in (6, 7, 8, 9, 10, 11, 12, 13):
            with self.subTest(version=version), self.assertRaises(ValueError):
                Contracts({**raw, 'version': version})
        raw['types']['Count'] = raw['types']['std.Count']
        with self.assertRaises(ValueError):
            Contracts(raw)

    def test_native_bindings_checked_at_compile_time(self):
        for alias, ref in [('cash', 'core.pose'), ('pose', 'core.missing'), ('missing', 'core.cash')]:
            raw = RULES.catalogue.model_dump(mode='json')
            raw['types']['core.Character']['properties'][alias] = ref
            with self.subTest(alias=alias), self.assertRaisesRegex(ValueError, '属性绑定'):
                Contracts(raw)

    def test_qualified_references_only(self):
        for name in ('core.Integer', 'core.Text', 'core.Boolean', 'core.Decimal', 'core.Enum', 'std.Percentage',
                     'std.Resource', 'std.Bounded', 'core.CharacterRef', 'core.ItemRef', 'spatial.Passage',
                     'social.Relationship', 'core.Character', 'core.Extensions', 'core.Details'):
            RULES.resolve(name)
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, '未定义类型'):
                RULES.resolve(name.split('.')[1])
        for decl in ('List<Text>', 'Optional<Body>', 'Map<Text,core.Item>', 'Map<core.Text,Item>'):
            with self.subTest(decl=decl), self.assertRaises(ValueError):
                RULES.resolve(decl)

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
        for spec, good, bad in [({'type': 'std.Resource', 'capacity': 5}, 5, 6),
                                ({'type': 'std.Bounded', 'min': -2, 'max': 2}, -2, -3),
                                ({'type': 'std.Percentage'}, 100, 101),
                                ({'type': 'core.Enum', 'values': ['a', 'b']}, 'a', 'c'),
                                ({'type': 'core.Integer'}, 1, True), ({'type': 'core.Boolean'}, True, 1),
                                ({'type': 'core.Text'}, '字', ''), ({'type': 'core.CharacterRef'}, 'anna', ''),
                                ({'type': 'core.ItemRef'}, 'book', '')]:
            entry = dict(spec, label='测试', value=good)
            request = turn({'extensions': {'sample': entry}})
            with self.subTest(spec=spec):
                RULES.turn.model_validate(request)
                short = dict(entry, type=spec['type'].split('.')[1])
                with self.assertRaises(ValueError):
                    RULES.turn.model_validate(turn({'extensions': {'sample': short}}))
                entry['value'] = bad
                with self.assertRaises(ValueError):
                    RULES.turn.model_validate(request)

    def test_registered_extensions(self):
        adapter = TypeAdapter(Extensions)
        schema = Draft202012Validator(RULES.schema('turn'))
        resource = {'current': 2, 'capacity': 5}
        for value in (False, '文字', 1, resource):
            entry = {'property': 'local.someId', 'value': value, 'lifecycle': {'policy': 'idle', 'turns': 2}}
            saved = adapter.validate_python({'sample': entry})['sample']
            self.assertIsInstance(saved, RegisteredExtension)
            self.assertEqual(saved.model_dump(exclude_none=True), entry)
            request = turn({'extensions': {'sample': entry}})
            schema.validate(request)
            edits = RULES.turn.model_validate(request).changes['characters']['anna']['extensions']
            self.assertEqual(edits.root['sample'], saved)
        for invalid in ({'property': 'someId'}, {'label': '名字'}, {'audience': 'hidden'}, {'type': 'std.Resource'},
                        {'importance': 'normal'}, {'remaining_minutes': 1}, {'value': None}, {'value': 1.5},
                        {'value': {'current': 1}}, {'value': dict(resource, capacity=True)},
                        {'value': dict(resource, other=0)}):
            with self.subTest(invalid=invalid):
                entries = {'sample': {**entry, **invalid}}
                with self.assertRaises(ValueError):
                    adapter.validate_python(entries)
                with self.assertRaises(ValueError):
                    RULES.turn.model_validate(turn({'extensions': entries}))

    def test_questionnaire_control_names(self):
        config = setting.story('old-town')
        types = creation.questionnaire(config, '初遇')['types']
        self.assertEqual([types[k] for k in ('name', 'height', 'weight', 'russian', 'age')],
                         ['Text', 'Height', 'Weight', 'Enum', 'Integer'])
        card, _ = creation.build(config, '初遇', None, {'height': '170.5', 'weight': '62.15'}, None)
        self.assertEqual((card.appearance.height_cm, card.appearance.weight_kg), ('170.5', '62.15'))
        config = setting.story('herbalist')
        _, edits = creation.build(config, config.default_start, None, {'talent': '辨认草药'}, None)
        self.assertEqual(edits['extensions']['talent']['type'], 'core.Text')

    def test_creation_registered_visibility(self):
        properties = {'story.note': {'type': 'core.Text', 'label': '备注'}}
        config = setting.story('old-town').model_copy(update={'definitions': {'properties': properties}})
        answers = {'other': '怕冷', '_extensions': {'cold': {'property': 'story.note', 'value': '怕冷'}}}
        _, edits = creation.build(config, '初遇', None, answers, None)
        self.assertEqual(edits['extensions']['cold']['property'], 'story.note')
        properties['story.note']['audience'] = 'public'
        with self.assertRaisesRegex(ValueError, '公开'):
            creation.build(config, '初遇', None, answers, None)


class ContractTest(unittest.TestCase):
    def setUp(self):
        self.start = initial('初遇', seed=1)

    def test_unified_profiles_and_control(self):
        self.assertNotIn('player_card', self.start)
        for person in self.start['characters'].values():
            self.assertNotIn('controller', person['profile'])
        for key, value in [('controlled_id', 'missing'), ('schema_version', 8), ('schema_version', 10)]:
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

    def test_studio_reference_targets(self):
        schema = RULES.schema('turn')
        routes = schema['properties']['routes']
        self.assertEqual(routes['x-key-target'], 'characters')
        self.assertEqual(next(iter(routes['patternProperties'].values()))['items']['x-target'], 'scenes')
        graph = schema['$defs']['GraphEdits']['properties']
        self.assertEqual(next(iter(graph['recall']['patternProperties'].values()))['x-target'], ['graph', 'events'])
        ref = next(iter(graph['events']['patternProperties'].values()))['anyOf'][0]['$ref']
        event = schema['$defs'][ref.split('/')[-1]]['properties']
        for key in ('participants', 'witnesses'):
            self.assertEqual(event[key]['items']['x-target'], 'characters')

    def test_optional_components_and_required_registry(self):
        data = deepcopy(self.start)
        person = data['characters']['anna']
        del person['body'], person['mind'], data['relationships']['anna->tursom']['affection']
        with self.assertRaises(ValueError):
            RULES.snapshot.model_validate(data)
        person['capabilities'].remove('biology.Body')
        person['capabilities'].remove('psychology.Mind')
        result = RULES.snapshot.model_validate(data)
        self.assertNotIn('body', result.characters['anna'].model_dump())
        self.assertNotIn('mind', result.characters['anna'].model_dump())
        self.assertIsNone(result.relationships['anna->tursom'].affection)
        for field in ('definitions', 'components', 'graph', 'rulesets', 'tracking'):
            missing = {k: v for k, v in data.items() if k != field}
            with self.subTest(field=field):
                with self.assertRaisesRegex(ValueError, field):
                    RULES.snapshot.model_validate(missing)
                with self.assertRaisesRegex(ValueError, field):
                    normalize(missing)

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
        for value in (-101, 101, False, 1.5):
            with self.assertRaises(ValueError):
                advance(self.start, turn({}, relationships={'anna->tursom': {'affection': value}}))

    def test_affection_limits(self):
        for value, op in ((-100, 'decrease'), (100, 'increase')):
            result = advance(self.start, turn({}, relationships={'anna->tursom': {'affection': value}}))
            self.assertEqual(result['relationships']['anna->tursom']['affection'], value)
            with self.assertRaises(ValueError):
                advance(result, turn({}, relationships={'anna->tursom': {'affection': {op: 1}}}))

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
        self.assertEqual(self.start, initial('初遇', seed=1))

    def test_extension(self):
        config = RULES.catalogue.model_dump(mode='json')
        config['types']['test.Focus'] = {'type': 'Bounded', 'min': 0, 'max': 10, 'operations': ['set', 'decrease']}
        config['types']['test.Effects'] = {'type': 'Flags', 'values': ['cold', 'sleepy']}
        config['types']['psychology.Mind']['fields'].update(focus='Optional<test.Focus>', effects='Optional<test.Effects>')
        config['properties']['test.focus'] = {'type': 'test.Focus', 'label': '专注度', 'audience': 'self'}
        config['types']['psychology.Mind']['properties']['focus'] = 'test.focus'
        contract = Contracts(config)
        from projection import panel
        from type_modules import builtin_definitions
        with patch('contracts.for_modules', return_value=contract):
            start = {**self.start, 'definitions': builtin_definitions()}
            state = advance(normalize(start), turn({'mind': {'focus': 8, 'effects': ['cold']}}))
            rows = {r['key']: r['value'] for r in panel(state, observer='anna', brief=True)}
            self.assertEqual(rows['mind.focus'], '8/10')
            self.assertNotIn('mind.effects', rows)
            for bad in [{'focus': 11}, {'focus': {'increase': 1}}, {'effects': ['cold', 'cold']}]:
                with self.assertRaises(ValueError):
                    advance(state, turn({'mind': bad}))

    def test_runtime_extensions(self):
        edit = turn({'extensions': {
            'queue_number': {'type': 'core.Integer', 'label': '排号', 'value': 12},
            'ticket': {'type': 'core.ItemRef', 'label': '票据', 'value': 'receipt'},
        }}, world={'extensions': {'curfew': {'type': 'core.Boolean', 'label': '已闭馆', 'value': False}}},
            items={'receipt': {'name': '回执', 'extensions': {
                'ink': {'type': 'core.Enum', 'label': '字迹', 'values': ['清晰', '模糊'], 'value': '清晰'},
                'issuer': {'type': 'core.CharacterRef', 'label': '开具人', 'value': 'anna'}}}},
            relationships={'anna->tursom': {'extensions': {
                'code_word': {'type': 'core.Text', 'label': '暗号', 'value': '红茶'}}}})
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

    def test_registered_resource_lifetime(self):
        entry = {'property': 'local.someId', 'value': {'current': 1, 'capacity': 2}, 'remaining_minutes': 2}
        request = turn({'extensions': {'reserve': entry}})
        request['definitions'] = {'properties': {'local.someId': {'type': 'std.Resource', 'label': '余量'}}}
        saved = advance(self.start, request)
        self.assertEqual(saved['characters']['anna']['extensions']['reserve'], dict(entry, lifecycle=None))
        value = {'current': 3, 'capacity': 4}
        updated = advance(saved, turn({'extensions': {'reserve': {'value': value}}}))
        self.assertEqual(updated['characters']['anna']['extensions']['reserve'],
                         dict(entry, lifecycle=None, remaining_minutes=1, value=value))
        self.assertNotIn('reserve', advance(updated, turn({}))['characters']['anna']['extensions'])

    def test_intimacy_extensions(self):
        saved = advance(self.start, turn({'intimacy': {'extensions': {
            'organ_thigh': {'type': 'core.Text', 'label': '腿缝', 'value': '怕痒', 'remaining_minutes': 5}}}}))
        intimacy = saved['characters']['anna']['intimacy']
        self.assertEqual(intimacy['extensions']['organ_thigh']['label'], '腿缝')
        self.assertEqual(normalize(saved), saved)
        with self.assertRaises(ValueError):
            advance(self.start, turn({'intimacy': {'extensions':
                                                   {'tension': {'type': 'core.Text', 'label': 'x', 'value': 'y'}}}}))

    def test_runtime_extension_guards(self):
        definition = {'type': 'std.Bounded', 'label': '专注', 'min': 0, 'max': 5, 'value': 4}
        saved = advance(self.start, turn({'extensions': {'focus': definition}}))
        for bad in [
            {'cash': definition}, {'body.stamina': definition}, {'focus': dict(definition, max=50)},
            {'focus': {'increase': 2}}, {'focus': {'value': True}}, {'focus': {'value': '3'}},
            {'unknown': {'value': 2}}, {'other': dict(definition, remaining_minutes=0)},
            {'ticket': {'type': 'core.ItemRef', 'label': '票', 'value': 'missing'}},
            {'unknown': {'type': 'Script', 'label': 'x', 'value': 'x'}},
        ]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                advance(saved, turn({'extensions': bad}))

if __name__ == '__main__':
    unittest.main()
