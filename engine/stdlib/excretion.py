"""可选固态排泄与残留模型：粪便使用质量单位，不混入流体账户。"""

from .declarations import StandardModule
from . import behavior


def build(m):
    grams = m.define('Grams', 'core.Integer', min=0)
    capacity = m.define('Capacity', 'core.Integer', min=1)
    cycle = m.define('CycleMinutes', 'core.Integer', min=1)
    progress = m.define('ProgressMinutes', 'core.Integer', min=0)
    consistency = m.define('StoolConsistency', 'core.Enum',
                           values=['hard', 'formed', 'soft', 'loose'])
    condition = m.define('WasteCondition', 'core.Enum',
                         values=['fresh', 'dry', 'contaminated', 'cleaned'])
    kind = m.define('WasteKind', 'core.Enum', values=['feces', 'other'])

    current = m.property('bowel_current', grams, '当前积存量', audience='self', unit='g')
    bowel_capacity = m.property('bowel_capacity', capacity, '积存容量', audience='self', unit='g')
    fill_amount = m.property('bowel_fill_amount', grams, '每周期产生量', audience='self', unit='g',
                             importance='low')
    cycle_minutes = m.property('bowel_cycle_minutes', cycle, '产生周期', audience='self', unit='分钟',
                               importance='low')
    progress_minutes = m.property('bowel_progress_minutes', progress, '周期进度', audience='self',
                                  unit='分钟', importance='low')
    urgency = m.property('bowel_urgency', 'std.Percentage', '便意/紧迫度', audience='self', unit='%')
    overflowing = m.property('bowel_overflowing', 'core.Boolean', '满溢', audience='self')
    consistency_prop = m.property('stool_consistency', consistency, '性状', audience='self', importance='low')
    produced = m.property('bowel_produced', grams, '累计产生量', audience='self', unit='g', importance='low')
    expelled = m.property('bowel_expelled', grams, '累计排出量', audience='self', unit='g', importance='low')
    leaked = m.property('bowel_leaked', grams, '累计漏出量', audience='self', unit='g', importance='low')

    m.component('Bowel',
                current=current,
                capacity=bowel_capacity,
                fill_amount=fill_amount,
                cycle_minutes=cycle_minutes,
                progress_minutes=progress_minutes,
                urgency=urgency,
                consistency=consistency_prop,
                overflowing=overflowing,
                produced=produced,
                expelled=expelled,
                leaked=leaked)

    waste_kind = m.property('waste_kind', kind, '残留种类', audience='observable', importance='low')
    waste_amount = m.property('waste_amount', grams, '残留量', audience='hidden', unit='g')
    waste_consistency = m.property('waste_consistency', consistency, '残留性状', audience='observable',
                                  importance='low')
    waste_condition = m.property('waste_condition', condition, '残留状态', audience='observable',
                                 importance='low')
    waste_notes = m.property('waste_notes', 'core.Text', '残留说明', audience='observable',
                             importance='low')
    for name in ('Stool', 'Residue'):
        m.component(name,
                    kind=waste_kind,
                    amount=waste_amount,
                    consistency=waste_consistency,
                    condition=waste_condition,
                    notes=waste_notes)


MODULE = StandardModule(
    build=build,
    time=behavior.settle_excretion,
    actions={
        'excretion.FillBowel': behavior.fill_bowel,
        'excretion.Defecate': behavior.defecate,
        'excretion.Expel': behavior.defecate,
        'excretion.LeakBowel': behavior.leak_bowel,
        'excretion.TransferStool': behavior.transfer_stool,
        'excretion.CleanResidue': behavior.clean_residue,
    },
)
