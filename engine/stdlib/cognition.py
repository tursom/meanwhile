from type_system.capabilities import Capability
from .declarations import StandardModule


def build(m):
    """记录当前判断、回忆或认知负荷。它们是当事人的报告，不改写世界图中的客观事件。"""
    # basis 区分亲历、转述、推断和假设。confidence 衡量相信程度，不是真实概率。
    basis = m.define('Evidence', 'core.Enum', values=['direct', 'reported', 'inferred', 'assumed'])
    confidence = m.define('Confidence', 'std.Percentage')
    clarity = m.define('RecallQuality', 'core.Enum', values=['fragmentary', 'partial', 'clear'])
    load = m.define('MentalLoad', 'std.Percentage')
    m.component('Appraisal',
                basis=m.property('basis', basis, '判断依据', audience='self'),
                confidence=m.property('confidence', confidence, '主观确信度', audience='self', unit='%'))
    # cue 是唤起回忆的线索；clarity 描述记得多清楚，并不保证回忆准确。
    m.component('Recall',
                cue=m.property('cue', 'core.Text', '回忆线索', audience='self', importance='low'),
                clarity=m.property('clarity', clarity, '回忆清晰度', audience='self'))
    m.component('Workload',
                load=m.property('load', load, '认知负荷', audience='self', unit='%'))


# 知识、计划和技能可以分别挂载。knowledge 不是世界图中的客观事件历史。
MODULE = StandardModule(build=build, capabilities={
    'cognition.Memory': Capability({'knowledge': ('List<core.Text>', [])}),
    'cognition.Planner': Capability({'intentions': ('List<core.Text>', [])}),
    'cognition.Skills': Capability({'skills': ('List<core.Text>', [])}),
})
