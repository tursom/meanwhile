"""psychology.Mind：个人的主观状态，不要求实体同时拥有 biology.Body。

mind 描述此刻的整体感受。针对某个对象的评价写入单向关系，例如
“身处陌生环境很不安”用 security，“对甲保持戒备”用指向甲的 vigilance。
"""

from type_system.capabilities import Capability
from .declarations import StandardModule
from .std import bindings, meter, optional_fields, prop, struct


# 各维度独立；高压力可以和高安全感并存。旁人看到的表情应写在 expression，
# 不要通过公开同名扩展把这些 self 数值透露给其他观察者。
PROPERTIES = {
    'psychology.mood': prop('psychology.Mood', '心情', 'self'),
    'psychology.stress': prop('std.Percentage', '压力', 'self'),
    'psychology.loneliness': prop('std.Percentage', '孤独感', 'self'),
    'psychology.social_anxiety': prop('std.Percentage', '社交焦虑', 'self'),
    'psychology.security': prop('std.Percentage', '安全感', 'self'),
}


TYPES = {
    # 心情有正负方向，0 是中性，None 才是未知。其他量表用 0 到 100 表示强度。
    'psychology.Mood': meter(-100, 100),
    'psychology.Mind': struct({
        **optional_fields(PROPERTIES),
        # 保留单一分数无法表达的混合情绪，例如 ['期待', '忐忑']。更新时给出完整列表。
        'emotions': 'List<core.Text>',
    }, properties=bindings(PROPERTIES)),
}


MODULE = StandardModule(types=TYPES, properties=PROPERTIES, capabilities={
    'psychology.Mind': Capability({'mind': ('psychology.Mind', {'emotions': []})}),
})
