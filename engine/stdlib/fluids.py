"""体液、分泌物和储备的通用描述。数量与转移仍由关系、账本或领域变换约束。"""

from functools import partial

from .declarations import StandardModule
from . import behavior


ACCOUNT_COMPONENTS = {
    'semen': 'fluids.SemenAccount',
    'precum': 'fluids.PrecumAccount',
    'vaginal_fluid': 'fluids.VaginalFluidAccount',
    'squirting_fluid': 'fluids.SquirtingFluidAccount',
    'saliva': 'fluids.SalivaAccount',
    'urine': 'fluids.UrineAccount',
    'sweat': 'fluids.SweatAccount',
    'tears': 'fluids.TearsAccount',
    'breast_milk': 'fluids.BreastMilkAccount',
    'blood': 'fluids.BloodAccount',
    'mucus': 'fluids.MucusAccount',
    'intestinal_fluid': 'fluids.IntestinalFluidAccount',
    'lubricant': 'fluids.LubricantAccount',
    'wax': 'fluids.WaxAccount',
    'oil': 'fluids.OilAccount',
    'other': 'fluids.OtherFluidAccount',
}


def build(m):
    substance = m.define('Substance', 'core.Enum',
                         values=['semen', 'precum', 'vaginal_fluid', 'squirting_fluid', 'saliva', 'urine',
                                 'sweat', 'tears', 'breast_milk', 'blood', 'mucus', 'intestinal_fluid',
                                 'lubricant', 'wax', 'oil', 'other'])
    condition = m.define('FluidCondition', 'core.Enum', values=['fresh', 'drying', 'dried', 'absorbed', 'cleaned'])
    viscosity = m.define('Viscosity', 'core.Enum', values=['thin', 'medium', 'thick'])
    fluid_visibility = m.define('FluidVisibility', 'core.Enum', values=['hidden', 'faint', 'visible'])
    cleanup_state = m.define('CleanupState', 'core.Enum',
                             values=['not_needed', 'pending', 'in_progress', 'complete'])
    enema_state = m.define('EnemaState', 'core.Enum', values=['prepared', 'administered', 'retained', 'expelled'])
    millilitres = m.define('Millilitres', 'core.Integer', min=0)
    secretion_progress = m.define('SecretionProgress', 'core.Integer', min=0, max=99)
    secretion_rate_type = m.define('SecretionRate', 'core.Integer', min=0)
    secretion_cooldown = m.define('SecretionCooldown', 'core.Integer', min=0)

    substance_prop = m.property('substance', substance, '物质种类', audience='self')
    volume = m.property('volume', millilitres, '数量', audience='self', unit='ml')
    condition_prop = m.property('condition', condition, '状态', audience='self', importance='low')
    stored = m.property('stored_volume', 'std.Resource', '储量', audience='self', unit='ml')
    rate = m.property('rate', millilitres, '漏出速度', audience='self', unit='ml/分钟', importance='low')
    production_rate = m.property('production_rate', millilitres, '产生速率', audience='self', unit='ml/分钟',
                                 importance='low')
    production_cooldown = m.property('production_cooldown', 'std.Count', '恢复冷却分钟', audience='self',
                                     unit='分钟', importance='low')
    production_trigger = m.property('production_trigger', 'core.Text', '产生条件/触发', audience='self',
                                    importance='low')
    age_minutes = m.property('age_minutes', 'std.Count', '留存分钟', audience='self', unit='分钟',
                             importance='low')
    temperature = m.property('temperature', 'core.Integer', '温度', audience='self', unit='°C', importance='low')
    viscosity_prop = m.property('viscosity', viscosity, '黏稠度', audience='self', importance='low')
    contamination = m.property('contamination', 'std.Percentage', '污染程度', audience='self', unit='%',
                               importance='low')
    visibility = m.property('visibility', fluid_visibility, '可见程度', audience='self', importance='low')
    cleanup_state_prop = m.property('cleanup_state', cleanup_state, '清理状态', audience='self')
    cleanup_method = m.property('cleanup_method', 'core.Text', '清理方式', audience='self', importance='low')
    cleanup_notes = m.property('cleanup_notes', 'core.Text', '清理备注', audience='self', importance='low')
    enema_solution = m.property('enema_solution', 'core.Text', '灌肠液', audience='self')
    enema_volume = m.property('enema_volume', millilitres, '灌肠量', audience='self', unit='ml')
    enema_temperature = m.property('enema_temperature', 'core.Integer', '灌肠温度', audience='self', unit='°C',
                                   importance='low')
    enema_retention = m.property('enema_retention', 'std.Count', '保留分钟', audience='self', unit='分钟',
                                 importance='low')
    enema_state_prop = m.property('enema_state', enema_state, '灌肠状态', audience='self')

    m.component('FluidBatch',
                substance=substance_prop,
                volume=volume,
                condition=condition_prop)
    m.component('FluidDeposit',
                substance=substance_prop,
                volume=volume,
                condition=condition_prop)
    # 储备的当前量与容量使用 std.Resource；容量由实例挂载时指定。
    m.component('FluidReservoir',
                substance=substance_prop,
                stored_volume=stored)
    m.component('Leakage',
                substance=substance_prop,
                rate=rate)
    m.component('FluidQuality',
                age=age_minutes,
                temperature=temperature,
                viscosity=viscosity_prop,
                contamination=contamination,
                visibility=visibility)
    m.component('FluidProduction',
                substance=substance_prop,
                rate=production_rate,
                cooldown=production_cooldown,
                trigger=production_trigger)
    m.component('Cleanup',
                state=cleanup_state_prop,
                method=cleanup_method,
                notes=cleanup_notes)
    m.component('Enema',
                solution=enema_solution,
                volume=enema_volume,
                temperature=enema_temperature,
                retention_minutes=enema_retention,
                state=enema_state_prop)

    secretion_rate = m.property('secretion_rate', secretion_rate_type, '分泌速率（0.01 ml/分钟）',
                                audience='self', unit='0.01ml/分钟', importance='low')
    secretion_response = m.property('secretion_response', secretion_rate_type, '每100%刺激增加的速率',
                                    audience='self', unit='0.01ml/分钟', importance='low')
    secretion_max_rate = m.property('secretion_max_rate', secretion_rate_type, '速率上限（0 为不限）',
                                    audience='self', unit='0.01ml/分钟', importance='low')
    secretion_threshold = m.property('secretion_threshold', 'std.Percentage', '反射触发阈值',
                                     audience='self', unit='%', importance='low')
    secretion_burst = m.property('secretion_burst', millilitres, '反射爆发基础量',
                                 audience='self', unit='ml', importance='low')
    secretion_burst_response = m.property('secretion_burst_response', millilitres, '每100%刺激的爆发增量',
                                          audience='self', unit='ml', importance='low')
    secretion_max_bolus = m.property('secretion_max_bolus', millilitres, '单次爆发上限（0 为不限）',
                                     audience='self', unit='ml', importance='low')
    secretion_cooldown_minutes = m.property('secretion_cooldown_minutes', secretion_cooldown,
                                            '反射冷却分钟', audience='self', unit='分钟', importance='low')
    secretion_cooldown_remaining = m.property('secretion_cooldown_remaining', secretion_cooldown,
                                              '剩余反射冷却', audience='self', unit='分钟', importance='low')
    secretion_progress_prop = m.property('secretion_progress', secretion_progress, '积分余数',
                                         audience='self', importance='low')
    secretion_outlet = m.property('secretion_outlet', 'core.Text', '分泌出口（空为自身储留）',
                                  audience='self', importance='low')
    m.component('Secretion',
                substance=substance_prop,
                baseline_rate=secretion_rate,
                response=secretion_response,
                threshold=secretion_threshold,
                burst=secretion_burst,
                burst_response=secretion_burst_response,
                max_bolus=secretion_max_bolus,
                max_rate=secretion_max_rate,
                cooldown_minutes=secretion_cooldown_minutes,
                cooldown_remaining=secretion_cooldown_remaining,
                progress=secretion_progress_prop,
                outlet=secretion_outlet)

    # 每个物质一个账户组件，按 (owner, substance) 唯一；同字段可在不同物质账户间复用。
    account_current = m.property('account_current', millilitres, '当前存量', audience='hidden', unit='ml')
    account_capacity = m.property('account_capacity', millilitres, '积存容量（0 为不限）',
                                  audience='hidden', unit='ml', importance='low')
    account_produced = m.property('account_produced', millilitres, '累计产生量',
                                  audience='hidden', unit='ml', importance='low')
    account_received = m.property('account_received', millilitres, '累计接收量',
                                  audience='hidden', unit='ml', importance='low')
    account_emitted = m.property('account_emitted', millilitres, '累计排出量',
                                 audience='hidden', unit='ml', importance='low')
    account_leaked = m.property('account_leaked', millilitres, '累计漏出量',
                                audience='hidden', unit='ml', importance='low')
    account_transferred = m.property('account_transferred_out', millilitres, '累计转移出去量',
                                     audience='hidden', unit='ml', importance='low')
    account_removed = m.property('account_removed', millilitres, '累计移除量',
                                 audience='hidden', unit='ml', importance='low')
    for component in ACCOUNT_COMPONENTS.values():
        m.component(component.split('.', 1)[1],
                    current=account_current,
                    capacity=account_capacity,
                    produced=account_produced,
                    received=account_received,
                    emitted=account_emitted,
                    leaked=account_leaked,
                    transferred_out=account_transferred,
                    removed=account_removed)


MODULE = StandardModule(
    build=build,
    actions={
        'fluids.TransferDeposit': behavior.transfer_deposit,
        'fluids.ConsumeDeposit': behavior.consume_deposit,
        'fluids.CleanDeposit': behavior.clean_deposit,
        'fluids.ApplyFlow': behavior.apply_flow,
        'fluids.TransferAccount': behavior.transfer_account,
        'fluids.SetAccountCapacity': behavior.set_account_capacity,
        'fluids.Apply': partial(behavior.apply_to_site, ingest=False),
        'fluids.Ingest': partial(behavior.apply_to_site, ingest=True),
        'fluids.Eject': behavior.eject,
        'fluids.SetSecretion': behavior.set_secretion,
        'fluids.TriggerSecretionBurst': behavior.trigger_secretion_burst,
        'fluids.Ejaculate': behavior.ejaculate,
        'fluids.Urinate': behavior.urinate,
    },
    time=behavior.settle_fluids,
)
