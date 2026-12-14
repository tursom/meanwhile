"""biology.Body：实体在当前故事线中的身体状态，存于 characters.<ID>.body。

没有 body 字段表示实体不具备该能力；有字段但某项为 None 表示尚未确定。
这些声明只约束数值，不指定随时间消耗或恢复的速度。变化来自回合写入或规则包。
"""

from type_system.capabilities import Capability
from .declarations import StandardModule
from .std import bindings, decimal, optional_fields, prop, resource, struct


# 数值描述标签所指的量。例如 satiety 越高越饱，sleepiness 越高越困。
# self 限制观察者面板，不妨碍叙述者从完整快照核对状态。
METERS = {
    'biology.satiety': prop('std.Percentage', '饱食度', 'self'),
    'biology.hydration': prop('std.Percentage', '水分', 'self'),
    'biology.sleepiness': prop('std.Percentage', '困倦', 'self'),
    'biology.hygiene': prop('std.Percentage', '卫生', 'self'),
    'biology.health': prop('std.Percentage', '健康', 'self'),
    'biology.thermal_comfort': prop('std.Percentage', '冷热舒适度', 'self'),
}
PROPERTIES = {'biology.stamina': prop('biology.Stamina', '体力', 'self'), **METERS}


TYPES = {
    # 体力是资源，不是百分比。100 是默认容量；每个实例的 current 受自己的
    # capacity 限制。手动扣减写 stamina.current: {decrease: 2}，未知时须先赋值。
    'biology.Stamina': resource(100),
    # 卡片里的 height_cm、weight_kg 只在初始化时提供基线。快照用十进制字符串，
    # 如 height: "168.5"、weight: "58.25"，单位不写进值里。
    'biology.Height': decimal(1, min=0, unit='cm'),
    'biology.Weight': decimal(2, min=0, unit='kg'),
    'biology.Body': struct({
        'height': 'Optional<biology.Height>',
        'weight': 'Optional<biology.Weight>',
        'stamina': 'biology.Stamina',
        **optional_fields(METERS),
        # 描述性状态按列表整体替换。需要独立计时或运算的效果应另建属性。
        'conditions': 'List<core.Text>',
    }, properties=bindings(PROPERTIES)),
}


MODULE = StandardModule(types=TYPES, properties=PROPERTIES, capabilities={
    # 只在创建实体时复制卡片基线。已有快照不随卡片更新；未知体力也不等于耗尽。
    'biology.Body': Capability(
        {'body': ('biology.Body', {'stamina': {'current': None}, 'conditions': []})},
        initializers={'body.height': 'appearance.height_cm', 'body.weight': 'appearance.weight_kg'},
    ),
})
