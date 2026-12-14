"""Package struct compilation and registry transaction boundaries."""

from copy import deepcopy
import unittest

from type_system.registry import GROUPS, Archetype, Package, Struct, TypeRegistry
from type_system.sdk import Module
from type_system.values import PRIMITIVES


VERSION = '1.0.0'


def package(module):
    return Package.model_validate(module.compile())


def coordinates(namespace='coords'):
    m = Module(namespace, VERSION)
    axis = m.property('axis', 'core.Integer', '坐标', audience='observable')
    point = m.struct('Point', x=axis, y=axis)
    m.component('Position', at=point)
    return m


class PackageStructsTest(unittest.TestCase):
    def setUp(self):
        data = {group: {} for group in GROUPS}
        data.update(types=deepcopy(PRIMITIVES), structs={}, archetypes={}, modules={}, stdlib={})
        self.registry = TypeRegistry(data)

    def assertRejected(self, *packages, official=False):
        data = self.registry.data
        before = deepcopy(data)
        with self.assertRaises(ValueError):
            self.registry.install(packages, official=official)
        self.assertIs(self.registry.data, data)
        self.assertEqual(data, before)

    def test_nested_ir_to_flat_fields(self):
        base = coordinates()
        self.assertEqual(base.compile()['definitions']['structs'], {
            'coords.Point': {'properties': {'x': 'coords.axis', 'y': 'coords.axis'}}})
        self.assertNotIn('structs', Module('empty', VERSION).compile()['definitions'])
        m = Module('route', VERSION, requires={'coords': VERSION})
        path = m.struct('Path', start='route.Stop', end='route.Stop')
        stop = m.struct('Stop', at='coords.Point', name=m.property('title', 'core.Text', '站名'))
        m.component('Plan', trip=path)
        site = m.node('Site', stop=stop)
        m.edge('Link', site, site, properties={'via': 'coords.Point'}, unique=False)
        data = self.registry.install([package(m), package(base)])
        bindings = {'at_x': 'coords.axis', 'at_y': 'coords.axis', 'name': 'route.title'}
        self.assertEqual(data['structs'][stop], {
            'type': 'Struct', 'properties': bindings,
            'fields': {'at_x': 'core.Integer', 'at_y': 'core.Integer', 'name': 'core.Text'}})
        self.assertEqual(data['components']['route.Plan']['properties'], {
            f'trip_{side}_{key}': value for side in ('start', 'end') for key, value in bindings.items()})
        schema = self.registry.graph_schema()
        self.assertEqual(schema['node_types'][site]['fields']['stop_name']['label'], '站名')
        edge = schema['edge_types']['route.Link']
        self.assertEqual(set(edge['fields']), {'via_x', 'via_y'})
        self.assertFalse(edge['unique'])
        self.assertEqual(edge['target'], site)

    def test_stdlib_reservation_and_pins(self):
        official = package(coordinates('economy'))
        m = Module('shop', VERSION, requires={'economy': VERSION})
        m.struct('Counter', place='economy.Point')
        m.archetype('Store', components={'economy.Position': {'at_x': 2, 'at_y': 3}})
        self.assertRejected(official)
        self.assertRejected(package(m))
        with self.assertRaises(ValueError):
            self.registry.declare(official.definitions, 'economy')
        with self.assertRaises(ValueError):
            self.registry.install_archetypes({'economy.Test': Archetype()}, 'economy')
        self.registry.data['stdlib'] = {'economy': VERSION}
        self.registry.install([official], official=True)
        for requires in ({}, {'economy': '2.0.0'}):
            m.requires = requires
            self.assertRejected(package(m))
        m.requires = {'economy': VERSION}
        data = self.registry.install([package(m)])
        self.assertEqual(data['structs']['shop.Counter']['properties']['place_x'], 'economy.axis')
        self.assertIn('shop.Store', data['archetypes'])
        self.assertEqual(data['stdlib'], {'economy': VERSION})
        self.assertRejected(package(m))

    def test_missing_direct_dependency_and_late_failure_roll_back_batch(self):
        base = package(coordinates())
        middle = Module('middle', VERSION, requires={'coords': VERSION})
        middle.struct('Place', at='coords.Point')
        end = Module('trip', VERSION, requires={'middle': VERSION})
        end.struct('Visit', stop='middle.Place')
        self.assertRejected(base, package(middle), package(end))
        end.requires['coords'] = VERSION
        end.archetype('Bad', components={'coords.Position': {'at': {'x': 0, 'y': 1}}})
        self.assertRejected(base, package(middle), package(end))

    def test_official_batch_also_validates_and_rolls_back(self):
        self.registry.data['stdlib'] = {'economy': VERSION, 'inventory': VERSION}
        economy = package(coordinates('economy'))
        inventory = Module('inventory', VERSION, requires={'economy': VERSION})
        inventory.struct('Shelf', at='economy.Point')
        inventory.archetype('Stock', components={'economy.Position': {'at_x': 1, 'at_y': False}})
        self.assertRejected(economy, package(inventory), official=True)
        inventory.archetypes['inventory.Stock']['components']['economy.Position']['at_y'] = 0
        self.registry.install([economy, package(inventory)], official=True)
        self.assertIn('inventory.Shelf', self.registry.data['structs'])

    def test_reserved_and_wrong_namespace(self):
        for name in ('core', 'std', 'local', 'graph', 'world', 'story'):
            with self.subTest(name=name), self.assertRaises(ValueError):
                Module(name, VERSION).compile()
        for name in ('core.Character', 'other.Point'):
            raw = coordinates().compile()
            raw['definitions']['structs'][name] = raw['definitions']['structs'].pop('coords.Point')
            raw['definitions']['components'] = {}
            self.assertRejected(Package.model_validate(raw))

    def test_cross_group_conflicts(self):
        for group in (*GROUPS, 'archetypes'):
            with self.subTest(group=group):
                raw = coordinates().compile()
                if group == 'archetypes':
                    raw[group] = {'coords.Point': {}}
                else:
                    raw['definitions'][group]['coords.Point'] = {
                        'types': {'base': 'core.Text'}, 'properties': {'type': 'core.Text', 'label': '点'},
                        'components': {'properties': {'x': 'coords.axis'}}, 'nodes': {},
                        'edges': {'source': 'core.Character', 'target': 'core.Scene'}}[group]
                self.assertRejected(Package.model_validate(raw))
        m = coordinates()
        with self.assertRaises(ValueError):
            m.archetype('Point')
        m.archetype('Actor')
        with self.assertRaises(ValueError):
            m.struct('Actor', at='coords.Point')

    def test_no_storage_contract_or_script_in_ir(self):
        for extra in ('fields', 'type', 'joins', 'readonly', 'script'):
            raw = coordinates().compile()
            raw['definitions']['structs']['coords.Point'][extra] = 'core.Character'
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                Package.model_validate(raw)
        self.registry.data['structs']['core.Character'] = {'type': 'Struct', 'fields': {'cash': 'core.Integer'}}
        for ref in ('core.Character', 'core.Integer', 'coords.Missing', 'coords.Position', 'coords.Point'):
            m = coordinates()
            m.definitions['structs']['coords.Point']['properties']['x'] = ref
            self.assertRejected(package(m))
        m = coordinates()
        m.property('bad', 'coords.Point', '坐标对')
        self.assertRejected(package(m))

    def test_expansion_limits_and_cycles(self):
        for bindings in ({'p': 'coords.Point', 'p_x': 'coords.axis'}, {'a' * 47: 'coords.Point'},
                         {f'p{i}': 'coords.Point' for i in range(17)}):
            m = coordinates()
            m.struct('Bad', **bindings)
            self.assertRejected(package(m))
        m = coordinates()
        m.node('Wide', **{f'p{i}': 'coords.Point' for i in range(13)})
        self.assertRejected(package(m))
        m = coordinates()
        m.struct('A', b='coords.B')
        m.struct('B', a='coords.A')
        self.assertRejected(package(m))

    def test_required_properties_and_graph_constraints(self):
        for value_type, metadata in [('core.Text', {'lifecycle': {'turns': 1, 'on_expire': 'remove'}}),
                                     ('core.Text', {'audience': 'self'}), ('std.Resource', {})]:
            m = Module('gear', VERSION)
            part = m.struct('Part', value=m.property('value', value_type, '属性', **metadata))
            if 'lifecycle' not in metadata:
                m.node('Record', part=part)
            self.assertRejected(package(m))

    def test_compiled_struct_validation_and_local_atomicity(self):
        data = self.registry.install([package(coordinates())])
        spec = data['structs']['coords.Point']
        Struct.model_validate(spec).validate_properties(data)
        for changes in ({'fields': {'x': 'core.Integer'}}, {'properties': {'x': 'coords.bad'}},
                        {'fields': {'x': 'core.Integer', 'y': 'core.Text'}}, {'script': 'run'}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                Struct.model_validate({**spec, **changes}).validate_properties(data)
        block = {'structs': {'local.Pin': {'properties': {'p': 'coords.Point'}}}}
        before = deepcopy(data)
        with self.assertRaises(ValueError):
            self.registry.declare({**block, 'nodes': {'local.Bad': {'properties': {'x': 'local.unknown'}}}})
        self.assertEqual(data, before)
        self.registry.declare(block)
        self.registry.declare({'components': {'local.Map': {'properties': {'pin': 'local.Pin'}}}})
        self.assertEqual(data['components']['local.Map']['properties']['pin_p_x'], 'coords.axis')
