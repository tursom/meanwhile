"""周期、妊娠与泌乳的可选状态。数值为虚构游戏数据，不构成现实医学判断。"""

from .declarations import StandardModule
from . import behavior


def build(m):
    cycle_phase = m.define('CyclePhase', 'core.Enum', values=['follicular', 'ovulation', 'luteal', 'menstruation'])
    pregnancy_state = m.define('PregnancyState', 'core.Enum',
                               values=['not_pregnant', 'possible', 'pregnant', 'postpartum'])
    lactation_state = m.define('LactationState', 'core.Enum', values=['none', 'producing'])
    contraception = m.define('Contraception', 'core.Enum',
                              values=['none', 'barrier', 'hormonal', 'permanent', 'other'])
    postpartum_state = m.define('PostpartumState', 'core.Enum', values=['recovering', 'stable', 'complications'])
    bleeding_level = m.define('BleedingLevel', 'core.Enum', values=['none', 'light', 'heavy'])
    reproduction_goal = m.define('ReproductionGoal', 'core.Enum', values=['avoid', 'possible', 'achieve'])
    risk_acceptance = m.define('RiskAcceptance', 'core.Enum', values=['none', 'low', 'medium', 'high'])

    contraception_prop = m.property('contraception', contraception, '避孕方式', audience='self',
                                    importance='low')
    m.component('Cycle',
                phase=m.property('phase', cycle_phase, '周期阶段', audience='self'),
                fertility=m.property('fertility', 'std.Percentage', '受孕概率', audience='self', unit='%'),
                contraception=contraception_prop)
    pregnancy_prop = m.property('pregnancy_state', pregnancy_state, '妊娠状态', audience='self')
    stage = m.property('stage', 'std.Percentage', '孕期进度', audience='self', unit='%', importance='low')
    due_in = m.property('due_in', 'std.Count', '预计天数', audience='self', unit='天', importance='low')
    m.component('Pregnancy', state=pregnancy_prop, stage=stage, due_in=due_in)
    lactation_prop = m.property('lactation_state', lactation_state, '泌乳状态', audience='self')
    milk = m.property('milk', 'std.Resource', '母乳储量', audience='self', unit='ml')
    m.component('Lactation', state=lactation_prop, milk=milk)

    postpartum_prop = m.property('postpartum_state', postpartum_state, '产后状态', audience='self')
    postpartum_recovery = m.property('postpartum_recovery', 'std.Percentage', '产后恢复进度', audience='self',
                                     unit='%', importance='low')
    bleeding = m.property('bleeding', bleeding_level, '出血状态', audience='self')
    postpartum_care = m.property('postpartum_care', 'core.Text', '产后照护', audience='self')
    recovery_days = m.property('recovery_days', 'std.Count', '恢复剩余天数', audience='self', unit='天',
                               importance='low')
    m.component('Postpartum',
                state=postpartum_prop,
                recovery=postpartum_recovery,
                bleeding=bleeding,
                care=postpartum_care,
                recovery_days=recovery_days)

    reproduction_goal_prop = m.property('reproduction_goal', reproduction_goal, '繁殖目标', audience='self')
    risk_acceptance_prop = m.property('risk_acceptance', risk_acceptance, '风险接受度', audience='self')
    medical_care = m.property('medical_care', 'core.Text', '医疗/照护安排', audience='self')
    plan_notes = m.property('plan_notes', 'core.Text', '计划备注', audience='self', importance='low')
    m.component('ReproductionPlan',
                goal=reproduction_goal_prop,
                risk_acceptance=risk_acceptance_prop,
                contraception=contraception_prop,
                medical_care=medical_care,
                notes=plan_notes)


MODULE = StandardModule(
    build=build,
    actions={
        'reproduction.FillMilk': behavior.fill_lactation,
        'reproduction.DrainMilk': behavior.drain_lactation,
    },
)
