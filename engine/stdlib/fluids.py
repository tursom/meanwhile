"""体液、分泌物和储备的通用描述。数量与转移仍由关系、账本或领域变换约束。"""

from .declarations import StandardModule
from . import behavior


def build(m):
    substance = m.define('Substance', 'core.Enum',
                         values=['semen', 'precum', 'vaginal_fluid', 'squirting_fluid', 'saliva', 'urine',
                                 'sweat', 'tears', 'breast_milk', 'blood', 'mucus', 'lubricant', 'wax', 'oil',
                                 'other'])
    condition = m.define('FluidCondition', 'core.Enum', values=['fresh', 'drying', 'dried', 'absorbed', 'cleaned'])
    viscosity = m.define('Viscosity', 'core.Enum', values=['thin', 'medium', 'thick'])
    fluid_visibility = m.define('FluidVisibility', 'core.Enum', values=['hidden', 'faint', 'visible'])
    cleanup_state = m.define('CleanupState', 'core.Enum',
                             values=['not_needed', 'pending', 'in_progress', 'complete'])
    enema_state = m.define('EnemaState', 'core.Enum', values=['prepared', 'administered', 'retained', 'expelled'])
    millilitres = m.define('Millilitres', 'core.Integer', min=0)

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


MODULE = StandardModule(
    build=build,
    actions={
        'fluids.TransferDeposit': behavior.transfer_deposit,
        'fluids.ConsumeDeposit': behavior.consume_deposit,
        'fluids.CleanDeposit': behavior.clean_deposit,
    },
)
