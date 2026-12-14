"""带周期的体液储备、膀胱蓄积与满溢结算。

数值是虚构游戏数据。时间结算只在普通回合按实际经过分钟推进，管理、读档和
零分钟设定调整不会补写历史；剂量、容量和漏液状态由组件实例显式配置。
"""

from .declarations import StandardModule
from . import behavior


def build(m):
    amount = m.define('Millilitres', 'core.Integer', min=0)
    cycle = m.define('CycleMinutes', 'core.Integer', min=1)
    progress = m.define('ProgressMinutes', 'core.Integer', min=0)
    kind = m.define('FluidKind', 'core.Enum',
                    values=['semen', 'urine', 'breast_milk', 'saliva', 'other'])

    content = m.property('content', kind, '内容物种类', audience='self')
    volume = m.property('volume', 'std.Resource', '储量', audience='self', unit='ml')
    fill_amount = m.property('fill_amount', amount, '每周期产生量', audience='self', unit='ml',
                             importance='low')
    fill_minutes = m.property('fill_minutes', cycle, '产生周期', audience='self', unit='分钟',
                              importance='low')
    progress_minutes = m.property('progress_minutes', progress, '周期进度', audience='self', unit='分钟',
                                  importance='low')
    overflowing = m.property('overflowing', 'core.Boolean', '满溢漏液', audience='self')
    urine_amount = m.property('urine_amount', amount, '每周期尿量', audience='self', unit='ml',
                              importance='low')
    cycle_minutes = m.property('cycle_minutes', cycle, '蓄尿周期', audience='self', unit='分钟',
                               importance='low')
    other_volume = m.property('other_volume', amount, '非尿液内容物体积', audience='self', unit='ml')
    other_content = m.property('other_content', 'core.Text', '非尿液内容物', audience='self')

    # 单一内容物的储备，例如精液、母乳或其他体液。容量由实例的 Resource 指定。
    m.component('Reservoir',
                content=content,
                volume=volume,
                fill_amount=fill_amount,
                fill_minutes=fill_minutes,
                progress_minutes=progress_minutes,
                overflowing=overflowing)
    # 膀胱分别记录总容量、尿液自动蓄积和非尿液灌入物；后两者共同占用总容量。
    m.component('Bladder',
                volume=volume,
                urine_amount=urine_amount,
                cycle_minutes=cycle_minutes,
                progress_minutes=progress_minutes,
                other_volume=other_volume,
                other_content=other_content,
                overflowing=overflowing)


MODULE = StandardModule(
    build=build,
    time=behavior.settle_physiology,
    actions={
        'physiology.FillReservoir': behavior.fill_reservoir,
        'physiology.DrainReservoir': behavior.drain_reservoir,
        'physiology.FillBladder': behavior.fill_bladder,
        'physiology.DrainBladder': behavior.drain_bladder,
    },
)
