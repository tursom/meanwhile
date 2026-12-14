"""社交模块有两种数据归属，不能互相推导。

characters.<甲>.intimacy 记录甲自己的状态；relationships['甲->乙'] 记录甲对乙的看法。
前者要求甲有 social.Intimacy，后者要求双方都有 social.Relations。建立甲到乙的
关系不会创建反向记录，也不表示乙知道甲的评价。
"""

from type_system.capabilities import Capability
from .declarations import StandardModule
from .std import bindings, labelled_enum, meter, optional_fields, prop, struct


INTIMACY = {
    # 只有明确的 willing 在下一模拟回合清空。unsure、pause、unwilling 保留到
    # 显式更新或清除；清空后的 None 也不表示同意。紧张度、舒适度和吸引力都不能代填。
    'social.willingness': prop('social.Willingness', '意愿', 'self', lifecycle={
        'turns': 1, 'when': {'equals': 'willing'}, 'on_expire': 'clear',
    }),
    'social.tension': prop('std.Percentage', '紧张度', 'self'),
    'social.physical_comfort': prop('std.Percentage', '身体舒适度', 'self'),
}
RELATIONSHIP = {
    # source 指箭头左端。好感有正负之分，其余数值是彼此独立的强度，不能相加打总分。
    'social.affection': prop('social.Affection', '好感', 'source'),
    'social.trust': prop('std.Percentage', '信任', 'source'),
    'social.familiarity': prop('std.Percentage', '熟悉度', 'source'),
    'social.dependence': prop('std.Percentage', '依赖', 'source'),
    'social.vigilance': prop('std.Percentage', '警惕', 'source'),
    # 熟悉度描述了解多少，亲近感描述心理距离。长期共事的对手可能很熟悉却不亲近。
    'social.closeness': prop('std.Percentage', '亲近感', 'source'),
    'social.respect': prop('std.Percentage', '尊重', 'source'),
    'social.admiration': prop('std.Percentage', '钦佩', 'source'),
    'social.loyalty': prop('std.Percentage', '忠诚', 'source'),
    'social.gratitude': prop('std.Percentage', '感激', 'source'),
    # 甲受到乙吸引的程度，不是乙对所有人共有的魅力值。
    'social.attraction': prop('std.Percentage', '吸引力', 'source'),
    'social.fear': prop('std.Percentage', '畏惧', 'source'),
    'social.resentment': prop('std.Percentage', '怨恨', 'source'),
    'social.jealousy': prop('std.Percentage', '嫉妒', 'source'),
    'social.guilt': prop('std.Percentage', '愧疚', 'source'),
    # address_form 保存习惯类别，不保存具体台词。interaction_stance 只描述本轮：
    # 即使甲暂时配合乙，也不会增加忠诚或降低戒备。没有 when 表示任意已知立场均过期。
    'social.address_form': prop('social.AddressForm', '称呼方式', 'source'),
    'social.interaction_stance': prop('social.InteractionStance', '互动立场', 'source', lifecycle={
        'turns': 1, 'on_expire': 'clear',
    }),
}
PROPERTIES = {**INTIMACY, **RELATIONSHIP}


TYPES = {
    'social.Willingness': labelled_enum(willing='愿意', unsure='迟疑', unwilling='不愿意', pause='暂停'),
    'social.AddressForm': labelled_enum(title='头衔', full_name='全名', surname='姓氏', given_name='名字',
                                        nickname='昵称', kinship='亲属称谓'),
    'social.InteractionStance': labelled_enum(neutral='中立', cooperative='合作', conciliatory='示好',
                                              guarded='戒备', evasive='回避', confrontational='对抗'),
    'social.Intimacy': struct({
        'extensions': 'core.Extensions',
        **optional_fields(INTIMACY),
    }, properties=bindings(INTIMACY)),
    # thresholds 是展示区间的下界，不是自动变更关系身份的触发器。
    'social.Affection': meter(-150, 150, thresholds={-150: '负向', 0: '中性', 1: '正向', 150: '满值'}),
    'social.Relationship': struct({
        'extensions': 'core.Extensions',
        # 身份、印象和承诺保留故事中的措辞，不由量表生成，也不自动安排履约任务。
        'identity': 'core.Text',
        **optional_fields(RELATIONSHIP),
        'impressions': 'List<core.Text>',
        'promises': 'List<core.Text>',
    }, properties=bindings(RELATIONSHIP)),
}


MODULE = StandardModule(
    types=TYPES, properties=PROPERTIES,
    capabilities={
        'social.Relations': Capability({}),
        'social.Intimacy': Capability({'intimacy': ('Optional<social.Intimacy>', None)}),
    },
    overrides={'core.Snapshot': {'relationships': 'Map<core.Text,social.Relationship>'}},
)
