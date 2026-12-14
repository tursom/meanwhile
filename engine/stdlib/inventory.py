from type_system.capabilities import Capability
from .declarations import StandardModule


def build(m):
    """描述包装、容器和批次。持有关系由下方 Carrier 记录，物品放置见 spatial.py。"""
    # 十进制用字符串，例如 mass: "0.125" 表示 125 克。单位不随数值传入。
    mass = m.define('Kilograms', 'core.Decimal', min=0, places=3)
    volume = m.define('Litres', 'core.Decimal', min=0, places=3)
    quantity = m.define('Quantity', 'core.Integer', min=1)
    seal = m.define('SealState', 'core.Enum', values=['intact', 'broken', 'resealed'])
    m.component('Package',
                mass=m.property('mass', mass, '包装毛重', audience='observable', unit='kg', importance='low'),
                volume=m.property('volume', volume, '包装体积', audience='observable', unit='L', importance='low'))
    # Package 描述包装本身；Container 是额定上限，不是剩余容量，也不自动检查超载。
    m.component('Container',
                load_limit=m.property('load_limit', mass, '额定载重', audience='observable', unit='kg'),
                capacity=m.property('capacity', volume, '标称容积', audience='observable', unit='L'))
    # 一批至少一件。清空批次时卸载 Lot，不写 quantity: 0。改数量不会生成或删除物品 ID。
    m.component('Lot',
                quantity=m.property('quantity', quantity, '批内件数', audience='self', unit='件'))
    m.component('Seal',
                seal=m.property('seal', seal, '封签状态', audience='observable'))


MODULE = StandardModule(build=build, capabilities={
    'inventory.Carrier': Capability({'inventory': ('List<core.ItemRef>', [])}),
})
