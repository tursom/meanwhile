"""P1/P2 玩法状态与高风险配置。只保存声明和结果，具体动作由故事或领域变换执行。"""

from .declarations import StandardModule
from functools import partial
from . import behavior


def build(m):
    climax_kind = m.define('ClimaxKind', 'core.Enum',
                            values=['ordinary', 'forced', 'multiple', 'dry', 'ruined', 'delayed', 'other'])
    release_plan = m.define('ReleasePlan', 'core.Enum',
                            values=['none', 'allowed', 'denied', 'edging_only', 'scheduled', 'other'])
    ejaculation_force = m.define('EjaculationForce', 'core.Enum', values=['none', 'weak', 'normal', 'strong'])
    ejaculation_state = m.define('EjaculationState', 'core.Enum', values=['idle', 'ready', 'ejaculating', 'spent'])
    training_kind = m.define('TrainingKind', 'core.Enum',
                             values=['dilation', 'endurance', 'chastity', 'ejaculation_control', 'lactation', 'other'])
    sensation_state = m.define('SensationState', 'core.Enum',
                               values=['none', 'tingling', 'warm', 'cold', 'aching', 'numb', 'overloaded'])
    mark_kind = m.define('MarkKind', 'core.Enum',
                         values=['tattoo', 'piercing', 'body_writing', 'bruise', 'bite', 'scratch', 'brand', 'other'])
    mark_permanence = m.define('MarkPermanence', 'core.Enum',
                               values=['temporary', 'semi_permanent', 'permanent'])
    mark_state = m.define('MarkState', 'core.Enum', values=['fresh', 'healing', 'healed', 'faded'])
    impact_mark = m.define('ImpactMark', 'core.Enum',
                           values=['none', 'redness', 'bruise', 'welt', 'broken_skin', 'healing'])
    thermal_kind = m.define('ThermalKind', 'core.Enum', values=['wax', 'ice', 'heat', 'cold', 'other'])
    electrical_state = m.define('ElectricalState', 'core.Enum', values=['idle', 'active', 'paused', 'ended'])
    risk_kind = m.define('RiskKind', 'core.Enum',
                         values=['suspension', 'sensory_deprivation', 'breath_control', 'knife', 'needle',
                                 'blood', 'electro', 'hypnosis', 'deep_insertion', 'fisting', 'enema', 'other'])
    risk_state = m.define('RiskState', 'core.Enum',
                          values=['declared', 'active', 'paused', 'ended', 'declined'])
    sense_level = m.define('SenseLevel', 'core.Enum', values=['open', 'reduced', 'blocked'])
    mobility_level = m.define('MobilityLevel', 'core.Enum', values=['free', 'limited', 'restrained'])
    deprivation_state = m.define('DeprivationState', 'core.Enum', values=['off', 'active', 'ended'])
    suspension_config = m.define('SuspensionConfig', 'core.Enum',
                                 values=['standing', 'horizontal', 'inverted', 'partial', 'full', 'other'])
    suspension_state = m.define('SuspensionState', 'core.Enum',
                                values=['planned', 'active', 'released', 'emergency'])
    hypnosis_state = m.define('HypnosisState', 'core.Enum',
                              values=['negotiating', 'trance', 'paused', 'emerged', 'ended'])
    hypnosis_after = m.define('HypnosisAfter', 'core.Enum',
                              values=['calm', 'confused', 'drop', 'needs_aftercare'])
    roleplay_kind = m.define('RoleplayKind', 'core.Enum',
                             values=['authority', 'boss_subordinate', 'teacher_student_adult',
                                     'doctor_patient', 'royal_servant', 'police_suspect', 'marriage_affair',
                                     'rivalry', 'fantasy', 'monster', 'other'])
    roleplay_state = m.define('RoleplayState', 'core.Enum', values=['negotiating', 'active', 'paused', 'ended'])
    group_kind = m.define('GroupKind', 'core.Enum',
                          values=['group', 'swinging', 'polyamory', 'public_performance', 'other'])
    group_state = m.define('GroupState', 'core.Enum', values=['planned', 'active', 'ended'])
    recording_mode = m.define('RecordingMode', 'core.Enum', values=['none', 'photo', 'audio', 'video', 'other'])

    millilitres = m.define('Millilitres', 'core.Integer', min=0)
    grams = m.define('Grams', 'core.Integer', min=0)

    # 高潮控制与射精记录：只记录结果和计划，不自动触发高潮或射精。
    release_plan_prop = m.property('release_plan', release_plan, '释放计划', audience='self', importance='low')
    last_climax = m.property('last_kind', climax_kind, '最近高潮类型', audience='self', importance='low')
    edge_count = m.property('edge_count', 'std.Count', '边缘控制次数', audience='self', importance='low')
    denied_count = m.property('denied_count', 'std.Count', '拒绝释放次数', audience='self', importance='low')
    ruined_count = m.property('ruined_count', 'std.Count', '毁掉高潮次数', audience='self', importance='low')
    forced_count = m.property('forced_count', 'std.Count', '强制高潮次数', audience='self', importance='low')
    m.component('ClimaxControl',
                release_plan=release_plan_prop,
                last_kind=last_climax,
                edge_count=edge_count,
                denied_count=denied_count,
                ruined_count=ruined_count,
                forced_count=forced_count)

    last_volume = m.property('last_volume', millilitres, '最近射精量', audience='self', unit='ml')
    requested_volume = m.property('requested_volume', millilitres, '请求射精量', audience='self', unit='ml',
                                  importance='low')
    actual_volume = m.property('actual_volume', millilitres, '实际射精量', audience='self', unit='ml')
    ejaculation_force_prop = m.property('force', ejaculation_force, '射精力道', audience='self', importance='low')
    ejaculation_state_prop = m.property('ejaculation_state', ejaculation_state, '射精状态', audience='self')
    m.component('Ejaculation',
                last_volume=last_volume,
                requested_volume=requested_volume,
                actual_volume=actual_volume,
                force=ejaculation_force_prop,
                state=ejaculation_state_prop)

    # 训练记录服务于扩张、耐受、贞操、射精控制与泌乳等长期变化。
    training_kind_prop = m.property('training_kind', training_kind, '训练类型', audience='self')
    sessions = m.property('sessions', 'std.Count', '累计训练次数', audience='self')
    training_progress = m.property('progress', 'std.Percentage', '训练进度', audience='self', unit='%')
    training_strain = m.property('strain', 'std.Percentage', '训练张力/疲劳', audience='self', unit='%',
                                 importance='low')
    cooldown = m.property('cooldown', 'std.Count', '恢复冷却分钟', audience='self', unit='分钟', importance='low')
    m.component('Training',
                kind=training_kind_prop,
                sessions=sessions,
                progress=training_progress,
                strain=training_strain,
                cooldown=cooldown)

    sensation_intensity = m.property('sensation_intensity', 'std.Percentage', '刺激强度', audience='self', unit='%')
    pain = m.property('pain', 'std.Percentage', '疼痛', audience='self', unit='%', importance='low')
    comfort = m.property('comfort', 'std.Percentage', '舒适度', audience='self', unit='%', importance='low')
    sensation_location = m.property('sensation_location', 'core.Text', '感受部位', audience='self',
                                    importance='low')
    sensation_state_prop = m.property('sensation_state', sensation_state, '感受状态', audience='self',
                                      importance='low')
    m.component('Sensation',
                intensity=sensation_intensity,
                pain=pain,
                comfort=comfort,
                location=sensation_location,
                state=sensation_state_prop)

    mark_kind_prop = m.property('mark_kind', mark_kind, '标记类型', audience='self', importance='low')
    mark_location = m.property('mark_location', 'core.Text', '标记位置', audience='self', importance='low')
    mark_permanence_prop = m.property('mark_permanence', mark_permanence, '标记持久度', audience='self',
                                      importance='low')
    mark_state_prop = m.property('mark_state', mark_state, '标记状态', audience='self', importance='low')
    mark_description = m.property('mark_description', 'core.Text', '标记说明', audience='self', importance='low')
    m.component('BodyMark',
                kind=mark_kind_prop,
                location=mark_location,
                permanence=mark_permanence_prop,
                state=mark_state_prop,
                description=mark_description)

    impact_intensity = m.property('impact_intensity', 'std.Percentage', '冲击强度', audience='self', unit='%')
    impact_count = m.property('impact_count', 'std.Count', '冲击次数', audience='self', importance='low')
    impact_location = m.property('impact_location', 'core.Text', '冲击部位', audience='self', importance='low')
    impact_pain = m.property('impact_pain', 'std.Percentage', '冲击疼痛', audience='self', unit='%',
                            importance='low')
    impact_comfort = m.property('impact_comfort', 'std.Percentage', '冲击舒适度', audience='self', unit='%',
                                importance='low')
    impact_mark_prop = m.property('impact_mark', impact_mark, '冲击痕迹', audience='self', importance='low')
    m.component('ImpactRecord',
                intensity=impact_intensity,
                count=impact_count,
                location=impact_location,
                pain=impact_pain,
                comfort=impact_comfort,
                mark_state=impact_mark_prop)

    thermal_record_kind = m.property('thermal_record_kind', thermal_kind, '温度刺激类型', audience='self')
    thermal_temperature = m.property('thermal_temperature', 'core.Integer', '温度', audience='self', unit='°C')
    thermal_duration = m.property('thermal_duration', 'std.Count', '持续时间', audience='self', unit='分钟',
                                  importance='low')
    thermal_comfort = m.property('thermal_comfort', 'std.Percentage', '温度舒适度', audience='self', unit='%',
                                 importance='low')
    thermal_mark = m.property('thermal_mark', impact_mark, '温度痕迹', audience='self', importance='low')
    m.component('ThermalRecord',
                kind=thermal_record_kind,
                temperature=thermal_temperature,
                duration=thermal_duration,
                comfort=thermal_comfort,
                mark_state=thermal_mark)

    electrical_intensity = m.property('electrical_intensity', 'std.Percentage', '电流强度', audience='self',
                                     unit='%')
    electrical_safe_limit = m.property('electrical_safe_limit', 'std.Percentage', '电流安全上限', audience='self',
                                      unit='%')
    electrode_places = m.property('electrode_places', 'core.Text', '电极位置', audience='self')
    electrical_play_state = m.property('electrical_play_state', electrical_state, '电刺激状态', audience='self')
    m.component('ElectricalPlay',
                intensity=electrical_intensity,
                safe_limit=electrical_safe_limit,
                electrode_places=electrode_places,
                state=electrical_play_state)

    # 高风险玩法：必须显式声明种类、范围、安全阈值、终止信号与恢复计划。
    risk_kind_prop = m.property('risk_kind', risk_kind, '高风险玩法类型', audience='self')
    risk_state_prop = m.property('risk_state', risk_state, '高风险协议状态', audience='self')
    risk_scope = m.property('risk_scope', 'core.Text', '协议范围', audience='self')
    safe_limit = m.property('safe_limit', 'core.Text', '安全阈值', audience='self')
    stop_signal = m.property('stop_signal', 'core.Text', '终止信号', audience='self')
    check_in = m.property('check_in', 'core.Text', '检查/确认方式', audience='self', importance='low')
    recovery_plan = m.property('recovery_plan', 'core.Text', '恢复计划', audience='self')
    risk_notes = m.property('risk_notes', 'core.Text', '补充记录', audience='self', importance='low')
    m.component('EdgePlay',
                kind=risk_kind_prop,
                state=risk_state_prop,
                scope=risk_scope,
                safe_limit=safe_limit,
                stop_signal=stop_signal,
                check_in=check_in,
                recovery_plan=recovery_plan,
                notes=risk_notes)

    sight = m.property('sight', sense_level, '视觉限制', audience='self')
    sound = m.property('sound', sense_level, '听觉限制', audience='self')
    touch = m.property('touch', sense_level, '触觉限制', audience='self')
    speech = m.property('speech', sense_level, '语言限制', audience='self')
    mobility = m.property('mobility', mobility_level, '行动限制', audience='self')
    deprivation_state_prop = m.property('deprivation_state', deprivation_state, '感官剥夺状态', audience='self')
    safe_signal = m.property('safe_signal', 'core.Text', '安全信号', audience='self')
    deprivation_duration = m.property('deprivation_duration', 'std.Count', '持续分钟', audience='self',
                                      unit='分钟', importance='low')
    m.component('SensoryDeprivation',
                sight=sight,
                sound=sound,
                touch=touch,
                speech=speech,
                mobility=mobility,
                state=deprivation_state_prop,
                safe_signal=safe_signal,
                duration=deprivation_duration)

    suspension_config_prop = m.property('suspension_config', suspension_config, '悬吊方式', audience='self')
    suspension_points = m.property('suspension_points', 'std.Count', '悬吊点数量', audience='self',
                                   importance='low')
    suspension_load = m.property('suspension_load', grams, '负载', audience='self', unit='g', importance='low')
    suspension_tension = m.property('suspension_tension', 'std.Percentage', '牵拉张力', audience='self', unit='%')
    suspension_duration = m.property('suspension_duration', 'std.Count', '悬吊分钟', audience='self',
                                     unit='分钟', importance='low')
    suspension_state_prop = m.property('suspension_state', suspension_state, '悬吊状态', audience='self')
    suspension_release_plan = m.property('suspension_release_plan', 'core.Text', '释放方案', audience='self')
    suspension_safe_signal = m.property('suspension_safe_signal', 'core.Text', '悬吊安全信号', audience='self')
    m.component('Suspension',
                configuration=suspension_config_prop,
                points=suspension_points,
                load=suspension_load,
                tension=suspension_tension,
                duration=suspension_duration,
                state=suspension_state_prop,
                release_plan=suspension_release_plan,
                safe_signal=suspension_safe_signal)

    hypnosis_depth = m.property('hypnosis_depth', 'std.Percentage', '催眠深度', audience='self', unit='%')
    suggestibility = m.property('suggestibility', 'std.Percentage', '暗示感受度', audience='self', unit='%')
    hypnosis_anchor = m.property('hypnosis_anchor', 'core.Text', '锚点/触发词', audience='self',
                                 importance='low')
    hypnosis_state_prop = m.property('hypnosis_state', hypnosis_state, '催眠状态', audience='self')
    post_state = m.property('post_state', hypnosis_after, '退出后状态', audience='self', importance='low')
    hypnosis_notes = m.property('hypnosis_notes', 'core.Text', '催眠记录', audience='self', importance='low')
    m.component('Hypnosis',
                depth=hypnosis_depth,
                suggestibility=suggestibility,
                anchor=hypnosis_anchor,
                exit_signal=stop_signal,
                state=hypnosis_state_prop,
                post_state=post_state,
                notes=hypnosis_notes)

    roleplay_kind_prop = m.property('roleplay_kind', roleplay_kind, '角色扮演类型', audience='self')
    roleplay_state_prop = m.property('roleplay_state', roleplay_state, '角色扮演状态', audience='self')
    roleplay_limits = m.property('roleplay_limits', 'core.Text', '戏内界限', audience='self')
    real_withdrawal_signal = m.property('real_withdrawal_signal', 'core.Text', '真实撤回信号', audience='self')
    roleplay_consent_note = m.property('roleplay_consent_note', 'core.Text', '同意与复盘备注', audience='self',
                                       importance='low')
    m.component('Roleplay',
                kind=roleplay_kind_prop,
                state=roleplay_state_prop,
                in_role_limits=roleplay_limits,
                real_withdrawal_signal=real_withdrawal_signal,
                consent_note=roleplay_consent_note)

    group_kind_prop = m.property('group_kind', group_kind, '群体/多人类型', audience='hidden')
    group_state_prop = m.property('group_state', group_state, '群体场景状态', audience='hidden')
    group_audience = m.property('group_audience', 'std.Count', '观众人数', audience='hidden', importance='low')
    group_recording = m.property('group_recording', recording_mode, '记录方式', audience='hidden',
                                 importance='low')
    group_consent_note = m.property('group_consent_note', 'core.Text', '参与同意备注', audience='hidden')
    m.component('GroupScene',
                kind=group_kind_prop,
                state=group_state_prop,
                audience=group_audience,
                recording=group_recording,
                consent_note=group_consent_note)


MODULE = StandardModule(
    build=build,
    actions={
        'play.StartEdgePlay': partial(behavior.edge_play, end=False),
        'play.EndEdgePlay': partial(behavior.edge_play, end=True),
        'play.SetSuspensionTension': behavior.suspension_tension,
    },
)
