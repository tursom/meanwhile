"""设备、玩具与束缚物的数据和外观。使用关系、锁定和实际效果由故事或领域变换声明。"""

from .declarations import StandardModule
from functools import partial
from . import behavior


def build(m):
    restraint_kind = m.define('RestraintKind', 'core.Enum',
                              values=['rope', 'cuffs', 'chains', 'collar', 'leash', 'harness', 'spreader_bar',
                                      'suspension', 'stocks', 'bondage_table', 'wall_restraints', 'cage',
                                      'blindfold', 'gag', 'hood', 'muzzle', 'mittens', 'chastity_belt',
                                      'chastity_cage', 'clamps', 'spreader', 'encasement', 'other'])
    restraint_state = m.define('RestraintState', 'core.Enum', values=['stored', 'applied', 'removed'])
    insertable_kind = m.define('InsertableKind', 'core.Enum',
                               values=['dildo', 'plug', 'beads', 'vibrator', 'remote_toy', 'suction_device',
                                       'inflatable_toy', 'sounding_rod', 'catheter', 'speculum', 'dilator',
                                       'enema_nozzle', 'strapon', 'pegging_harness', 'double_dildo',
                                       'wearable_dildo', 'prostate_massager', 'sex_machine', 'other'])
    status = m.define('DeviceStatus', 'core.Enum', values=['stored', 'applied', 'active', 'removed'])
    vibration = m.define('VibrationMode', 'core.Enum', values=['none', 'low', 'medium', 'high'])
    material = m.define('Material', 'core.Enum',
                        values=['rope', 'leather', 'latex', 'rubber', 'plastic', 'metal', 'silicone', 'glass',
                                'wood', 'fabric', 'other'])
    chastity_state = m.define('ChastityState', 'core.Enum', values=['unlocked', 'locked'])
    weight_kind = m.define('WeightKind', 'core.Enum',
                           values=['scrotal', 'clitoral', 'nipple', 'body', 'other'])
    tool_kind = m.define('ToolKind', 'core.Enum',
                         values=['hand', 'paddle', 'crop', 'flogger', 'cane', 'whip', 'belt', 'tickler',
                                 'brush', 'strap', 'pinwheel', 'other'])
    thermal_kind = m.define('ThermalKind', 'core.Enum', values=['wax', 'ice', 'heat', 'cold', 'other'])
    power_source = m.define('PowerSource', 'core.Enum', values=['none', 'manual', 'battery', 'mains', 'other'])
    device_mode = m.define('DeviceMode', 'core.Enum', values=['off', 'manual', 'continuous', 'pulsed', 'remote'])
    safety_state = m.define('SafetyState', 'core.Enum', values=['ready', 'active', 'stopped'])
    hygiene_state = m.define('HygieneState', 'core.Enum', values=['clean', 'used', 'soiled', 'needs_cleaning'])
    sensation_kind = m.define('SensationKind', 'core.Enum',
                              values=['impact', 'temperature', 'electrical', 'edge', 'needle', 'blood', 'breath',
                                      'other'])
    catheter_type = m.define('CatheterType', 'core.Enum', values=['straight', 'indwelling', 'other'])
    drainage_mode = m.define('DrainageMode', 'core.Enum', values=['none', 'open', 'closed'])
    catheter_state = m.define('CatheterState', 'core.Enum', values=['stored', 'inserted', 'removed'])
    receptacle_kind = m.define('ReceptacleKind', 'core.Enum',
                               values=['mouth', 'vaginal', 'anal', 'neutral', 'other'])
    attachment_mode = m.define('ToyAttachmentMode', 'core.Enum', values=['inserted', 'coupled', 'worn'])
    end_label = m.define('EndLabel', 'core.Enum', values=['a', 'b'])
    coupling_state = m.define('CouplingState', 'core.Enum', values=['unlocked', 'locked'])
    coupling_flex = m.define('CouplingFlexibility', 'core.Enum', values=['rigid', 'flexible'])
    channel_state = m.define('ChannelState', 'core.Enum', values=['open', 'blocked'])
    coupling_ends = m.define('CouplingEndCount', 'core.Integer', min=1, max=2)
    millimetres = m.define('Millimetres', 'core.Integer', min=0)
    millilitres = m.define('Millilitres', 'core.Integer', min=0)
    grams = m.define('Grams', 'core.Integer', min=0)

    # 各设备的种类枚举不同，属性分别声明；物理外观与私密锁定信息分开。
    restraint_kind_prop = m.property('restraint_kind', restraint_kind, '束缚种类', audience='observable',
                                     importance='low')
    restraint_state_prop = m.property('restraint_state', restraint_state, '束缚状态', audience='self')
    insertable_kind_prop = m.property('insertable_kind', insertable_kind, '插入物种属', audience='observable',
                                      importance='low')
    device_status_prop = m.property('status', status, '设备状态', audience='self')
    vibration_prop = m.property('vibration', vibration, '振动档位', audience='observable', importance='low')
    material_prop = m.property('material', material, '材质', audience='observable', importance='low')
    chastity_state_prop = m.property('chastity_state', chastity_state, '锁闭状态', audience='observable')
    key_item = m.property('key_item', 'core.ItemRef', '钥匙物品', audience='self', importance='low')
    keyholder = m.property('keyholder', 'core.CharacterRef', '钥匙持有人', audience='self', importance='low')
    weight_kind_prop = m.property('weight_kind', weight_kind, '坠重种类', audience='observable', importance='low')
    mass = m.property('mass', grams, '质量', audience='observable', unit='g', importance='low')
    tool_kind_prop = m.property('tool_kind', tool_kind, '冲击工具种类', audience='observable', importance='low')
    length = m.property('length', millimetres, '长度', audience='observable', unit='mm', importance='low')
    girth = m.property('girth', millimetres, '围度', audience='observable', unit='mm', importance='low')
    thermal_kind_prop = m.property('thermal_kind', thermal_kind, '温度工具种类', audience='observable',
                                   importance='low')
    temperature = m.property('temperature', 'core.Integer', '温度', audience='observable', unit='°C',
                             importance='low')
    device_power = m.property('device_power', power_source, '电源方式', audience='self', importance='low')
    device_intensity = m.property('device_intensity', 'std.Percentage', '强度', audience='self', unit='%')
    device_max_intensity = m.property('device_max_intensity', 'std.Percentage', '最大安全强度', audience='self',
                                     unit='%')
    device_mode_prop = m.property('device_mode', device_mode, '运行模式', audience='self', importance='low')
    safe_limit = m.property('safe_limit', 'std.Percentage', '安全上限', audience='self', unit='%')
    max_duration = m.property('max_duration', 'std.Count', '最长持续时间', audience='self', unit='分钟')
    stop_condition = m.property('stop_condition', 'core.Text', '终止条件', audience='self')
    safety_state_prop = m.property('safety_state', safety_state, '安全状态', audience='self', importance='low')
    hygiene_state_prop = m.property('hygiene_state', hygiene_state, '清洁状态', audience='self',
                                    importance='low')
    uses_since_clean = m.property('uses_since_clean', 'std.Count', '使用后未清洁次数', audience='self',
                                  importance='low')
    clean_note = m.property('clean_note', 'core.Text', '清洁备注', audience='self', importance='low')
    sensation_kind_prop = m.property('sensation_kind', sensation_kind, '感官工具种类', audience='observable',
                                     importance='low')
    catheter_kind_prop = m.property('catheter_kind', catheter_type, '导尿管类型', audience='observable',
                                    importance='low')
    catheter_size = m.property('catheter_size', millimetres, '导管口径', audience='observable', unit='mm',
                               importance='low')
    balloon_volume = m.property('balloon_volume', millilitres, '球囊容量', audience='self', unit='ml',
                                importance='low')
    drainage = m.property('drainage', drainage_mode, '引流状态', audience='self', importance='low')
    catheter_state_prop = m.property('catheter_state', catheter_state, '导尿管状态', audience='self')
    receptacle_kind_prop = m.property('receptacle_kind', receptacle_kind, '容纳腔类型',
                                      audience='observable', importance='low')
    receptacle_depth = m.property('receptacle_depth', millimetres, '最大容纳深度', audience='observable',
                                  unit='mm', importance='low')
    receptacle_girth = m.property('receptacle_girth', millimetres, '最大容纳围度', audience='observable',
                                  unit='mm', importance='low')

    attachment_device = m.property('attachment_device', 'core.ItemRef', '连接玩具', audience='self')
    attachment_end = m.property('attachment_end', end_label, '玩具端', audience='self', importance='low')
    attachment_mode_prop = m.property('attachment_mode', attachment_mode, '连接方式', audience='self')
    coupling_ends_prop = m.property('coupling_ends', coupling_ends, '端数', audience='observable', importance='low')
    coupling_state_prop = m.property('coupling_state', coupling_state, '耦合锁状态', audience='observable')
    coupling_span = m.property('coupling_span', millimetres, '两端内端面间距', audience='observable',
                               unit='mm', importance='low')
    coupling_flexibility = m.property('coupling_flexibility', coupling_flex, '刚性/弹性',
                                      audience='observable', importance='low')
    coupling_max_extension = m.property('coupling_max_extension', millimetres, '最大允许伸长',
                                        audience='observable', unit='mm', importance='low')
    coupling_through = m.property('coupling_through', 'core.Boolean', '带贯通通道', audience='observable')
    coupling_channel = m.property('coupling_channel', channel_state, '通道状态', audience='self')
    coupling_pressure = m.property('coupling_pressure', 'std.Percentage', '轴向压力/张力',
                                   audience='self', unit='%')
    coupling_max_pressure = m.property('coupling_max_pressure', 'std.Percentage', '压力安全上限',
                                       audience='self', unit='%')
    end_min_girth = m.property('end_min_girth', millimetres, '端部最小口径', audience='observable',
                               unit='mm', importance='low')
    end_max_girth = m.property('end_max_girth', millimetres, '端部最大口径', audience='observable',
                               unit='mm', importance='low')
    end_length = m.property('end_length', millimetres, '端部覆盖长度', audience='observable',
                            unit='mm', importance='low')

    m.component('Restraint',
                kind=restraint_kind_prop,
                state=restraint_state_prop,
                material=material_prop)
    m.component('Insertable',
                kind=insertable_kind_prop,
                material=material_prop,
                girth=girth,
                length=length,
                vibration=vibration_prop,
                status=device_status_prop)
    # key_item/keyholder 是私密引用；普通观察者只能看到是否锁闭。
    m.component('Chastity',
                state=chastity_state_prop,
                key_item=key_item,
                keyholder=keyholder)
    m.component('Weight',
                kind=weight_kind_prop,
                mass=mass,
                status=device_status_prop)
    m.component('ImpactTool',
                kind=tool_kind_prop,
                material=material_prop,
                length=length)
    m.component('ThermalTool',
                kind=thermal_kind_prop,
                temperature=temperature)
    m.component('DeviceControl',
                power=device_power,
                intensity=device_intensity,
                max_intensity=device_max_intensity,
                mode=device_mode_prop,
                state=device_status_prop)
    m.component('DeviceSafety',
                safe_limit=safe_limit,
                max_duration=max_duration,
                stop_condition=stop_condition,
                state=safety_state_prop)
    m.component('DeviceHygiene',
                state=hygiene_state_prop,
                uses_since_clean=uses_since_clean,
                note=clean_note)
    m.component('SensationTool',
                kind=sensation_kind_prop,
                material=material_prop,
                intensity=device_intensity,
                max_intensity=device_max_intensity,
                state=device_status_prop)
    m.component('Catheter',
                kind=catheter_kind_prop,
                size=catheter_size,
                balloon_volume=balloon_volume,
                drainage=drainage,
                state=catheter_state_prop)
    m.component('Receptacle',
                kind=receptacle_kind_prop,
                material=material_prop,
                depth=receptacle_depth,
                girth=receptacle_girth)

    m.component('ToyAttachment',
                device=attachment_device,
                end=attachment_end,
                mode=attachment_mode_prop)
    m.component('Coupling',
                ends=coupling_ends_prop,
                state=coupling_state_prop,
                span=coupling_span,
                flexibility=coupling_flexibility,
                max_extension=coupling_max_extension,
                through=coupling_through,
                channel_state=coupling_channel,
                pressure=coupling_pressure,
                max_pressure=coupling_max_pressure,
                a_min_girth=end_min_girth,
                a_max_girth=end_max_girth,
                a_length=end_length,
                b_min_girth=end_min_girth,
                b_max_girth=end_max_girth,
                b_length=end_length,
                key_item=key_item,
                keyholder=keyholder)


MODULE = StandardModule(
    build=build,
    actions={
        'devices.LockChastity': partial(behavior.chastity, unlock=False),
        'devices.UnlockChastity': partial(behavior.chastity, unlock=True),
        'devices.SetDeviceIntensity': behavior.intensity,
        'devices.CleanDevice': behavior.clean_device,
        'devices.ApplyRestraint': partial(behavior.restraint, apply=True),
        'devices.RemoveRestraint': partial(behavior.restraint, apply=False),
        'devices.ApplyInsertable': partial(behavior.insertable, apply=True),
        'devices.RemoveInsertable': partial(behavior.insertable, apply=False),
        'devices.AttachWeight': partial(behavior.attach_weight, remove=False),
        'devices.RemoveWeight': partial(behavior.attach_weight, remove=True),
        'devices.SetDeviceMode': behavior.set_device_mode,
        'devices.InsertToy': behavior.insert_toy,
        'devices.RemoveToy': behavior.remove_toy,
        'devices.AttachCouplingEnd': behavior.attach_coupling_end,
        'devices.DetachCouplingEnd': behavior.detach_coupling_end,
        'devices.LockCoupling': behavior.lock_coupling,
        'devices.UnlockCoupling': behavior.unlock_coupling,
        'devices.ApplyCouplingPressure': behavior.apply_coupling_pressure,
        'devices.SetCouplingChannel': behavior.set_coupling_channel,
        'devices.TransferThroughCoupling': behavior.coupling_flow,
    },
)
