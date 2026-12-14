"""身体动作、姿势和手持状态。三种能力独立挂载，不要求实体具备生理量表。"""

from type_system.capabilities import Capability
from .declarations import StandardModule
from .std import enum, prop, struct


MODULE = StandardModule(
    types={
        'core.Posture': enum('standing', 'sitting', 'lying', 'crouching', 'bending', 'kneeling', 'other'),
        'core.Hands': struct({'left': 'Optional<core.ItemRef>', 'right': 'Optional<core.ItemRef>'}),
    },
    capabilities={
        # hands 只能引用自己 inventory 中的物品，不另建一份所有权记录。
        'anatomy.Hands': Capability({'hands': ('core.Hands', {})}, ('inventory.Carrier',)),
        # gaze 指向人物实例，gaze_scene 描述所看的景物，两者不能同时非空。
        'anatomy.Expression': Capability({'expression': ('Optional<core.Text>', None),
                                          'gaze': ('Optional<core.CharacterRef>', None),
                                          'gaze_scene': ('Optional<core.Text>', None)}),
        # posture 是可供规则匹配的姿势枚举；pose 与 pose_brief 分别是动作全文和摘要。
        'anatomy.Pose': Capability({'pose': ('core.Text', ''), 'pose_brief': ('Optional<core.Text>', None),
                                    'posture': ('Optional<core.Posture>', None)}),
    },
    actor_properties={
        'core.pose': prop('core.Text', '姿势', 'observable', 'high'),
        'core.pose_brief': prop('core.Text', '动作', 'observable', 'low'),
    },
)
