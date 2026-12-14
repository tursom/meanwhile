from .declarations import StandardModule


def build(m):
    """按工单区分内部计划、公开看板和质检结论。多批并行时每批使用独立的主体。"""
    size = m.define('BatchSize', 'core.Integer', min=1, operations=['set'])
    duration = m.define('CycleMinutes', 'core.Integer', min=1, operations=['set'])
    phase = m.define('Phase', 'core.Enum', values=['queued', 'running', 'paused', 'finished', 'cancelled'])
    completion = m.define('Completion', 'std.Percentage')
    verdict = m.define('Verdict', 'core.Enum', values=['pending', 'pass', 'rework', 'reject'])
    # cycle 是整批的标准分钟数，不是单件工时或自动倒计时。
    m.component('Specification',
                batch_size=m.property('batch_size', size, '每批计划产量', audience='hidden', unit='件'),
                cycle=m.property('cycle', duration, '每批标准工时', audience='hidden', unit='分钟'))
    # completion 达到 100 不会自动改为 finished、通过质检或增加库存。
    # 需要这些联动时，由故事在对应回合明确结算。
    m.component('JobBoard',
                phase=m.property('phase', phase, '看板工况', audience='observable'),
                completion=m.property('completion', completion, '看板进度', audience='observable', unit='%'))
    m.component('Inspection',
                verdict=m.property('verdict', verdict, '内部质检结论', audience='hidden'))


MODULE = StandardModule(build=build)
