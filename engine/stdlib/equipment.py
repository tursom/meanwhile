from type_system.capabilities import Capability
from .declarations import StandardModule
from .std import prop


def build(m):
    """装备的设计和状态随物品走；谁穿着它由人物侧的穿戴状态描述。"""
    slot = m.define('Slot', 'core.Enum', values=['head', 'torso', 'legs', 'feet', 'hands', 'back', 'accessory'])
    layer = m.define('Layer', 'core.Enum', values=['inner', 'middle', 'outer'])
    wear = m.define('Wear', 'core.Enum', values=['pristine', 'scuffed', 'worn', 'damaged'])
    durability = m.define('Durability', 'std.Resource', capacity=100)
    m.component('Cut',
                slot=m.property('slot', slot, '适穿部位', audience='observable', importance='low'),
                layer=m.property('layer', layer, '设计穿戴层', audience='observable', importance='low'))
    # 外观磨损可以被旁人看见，实际耐久仅持有人可见。两者没有固定换算关系。
    m.component('Exterior',
                wear=m.property('wear', wear, '外观磨损', audience='observable'))
    # 初次挂载资源要给出两项，例如 durability: {current: 6, capacity: 10}。
    # 后续 durability: {decrease: 1} 只扣当前值。此处与原生 stamina.current 路径不同。
    m.component('Condition',
                durability=m.property('durability', durability, '剩余耐久', audience='self'))


# outfit 是按部位组织的文字描述，不转移物品所有权。outerwear 只在读取时拼接。
MODULE = StandardModule(
    build=build,
    capabilities={'equipment.Wearable': Capability({'outfit': ('Map<core.Text,core.Text>', {})})},
    actor_properties={'core.outerwear': prop('core.Text', '外装', 'observable', 'low')},
    joins={'outerwear': {'source': 'outfit', 'keys': ['coat', 'home', 'top', 'bottom', 'shoes'], 'separator': ' · '}},
)
