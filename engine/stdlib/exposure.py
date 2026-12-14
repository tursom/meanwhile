"""衣物覆盖、可见表现和暴露状态。只描述外观；真实私密状态仍由其他模块保存。"""

from .declarations import StandardModule
from functools import partial
from . import behavior


def build(m):
    slot = m.define('GarmentSlot', 'core.Enum',
                    values=['head', 'torso', 'arms', 'legs', 'genitals', 'feet', 'accessory', 'other'])
    coverage_state = m.define('CoverageState', 'core.Enum', values=['worn', 'removed', 'displaced', 'soaked'])
    visibility = m.define('VisibilityLevel', 'core.Enum', values=['none', 'slight', 'obvious'])
    publicness = m.define('Publicness', 'core.Enum', values=['private', 'semi_public', 'public', 'performance'])
    lighting = m.define('Lighting', 'core.Enum', values=['dark', 'dim', 'bright'])
    recording_mode = m.define('RecordingMode', 'core.Enum', values=['none', 'photo', 'audio', 'video', 'other'])
    notice_source = m.define('NoticeSource', 'core.Enum',
                             values=['seen', 'heard', 'felt', 'told', 'inferred', 'recording', 'other'])
    privacy_expectation = m.define('PrivacyExpectation', 'core.Enum', values=['high', 'medium', 'low', 'none'])
    performance_role = m.define('PerformanceRole', 'core.Enum', values=['performer', 'watcher', 'participant'])
    performance_state = m.define('PerformanceState', 'core.Enum', values=['planned', 'active', 'ended'])

    m.component('Coverage',
                slot=m.property('slot', slot, '覆盖部位', audience='observable', importance='low'),
                state=m.property('state', coverage_state, '穿着状态', audience='observable'),
                wetness=m.property('wetness', 'std.Percentage', '潮湿程度', audience='observable', unit='%'))
    # 这些是经过观察者过滤的可见表现，不复制底层私密数值。
    m.component('VisibleState',
                bulge=m.property('bulge', visibility, '可见鼓起', audience='observable', importance='low'),
                outline=m.property('outline', visibility, '可见轮廓', audience='observable', importance='low'),
                wet_patch=m.property('wet_patch', visibility, '可见湿痕', audience='observable', importance='low'),
                visible_device=m.property('visible_device', visibility, '装置可见', audience='observable',
                                         importance='low'))

    # 场景公开程度与目击记录；目击知识属于人物的主观状态。
    m.component('ExposureContext',
                publicness=m.property('publicness', publicness, '公开程度', audience='observable'),
                lighting=m.property('lighting', lighting, '光线条件', audience='observable', importance='low'),
                crowd=m.property('crowd', 'std.Count', '现场人数', audience='observable', importance='low'),
                recording=m.property('context_recording', recording_mode, '记录设备', audience='hidden',
                                     importance='low'),
                privacy_expectation=m.property('privacy_expectation', privacy_expectation, '隐私预期',
                                               audience='hidden', importance='low'))
    m.component('WitnessKnowledge',
                source=m.property('notice_source', notice_source, '得知方式', audience='self'),
                confidence=m.property('notice_confidence', 'std.Percentage', '确信度', audience='self', unit='%'),
                about=m.property('notice_about', 'core.Text', '目击/得知内容', audience='self'),
                note=m.property('notice_note', 'core.Text', '知识备注', audience='self', importance='low'))
    m.component('PublicPerformance',
                role=m.property('performance_role', performance_role, '参与角色', audience='self'),
                audience=m.property('audience_size', 'std.Count', '观众人数', audience='self', importance='low'),
                recording=m.property('performance_recording', recording_mode, '记录方式', audience='self',
                                     importance='low'),
                state=m.property('performance_state', performance_state, '表演状态', audience='self'),
                consent_note=m.property('performance_consent_note', 'core.Text', '观众/参与同意备注',
                                        audience='self', importance='low'))


MODULE = StandardModule(
    build=build,
    actions={
        'exposure.DisplaceCoverage': partial(behavior.coverage, displace=True),
        'exposure.RestoreCoverage': partial(behavior.coverage, displace=False),
        'exposure.WetCoverage': behavior.wet_coverage,
        'exposure.SetVisibleState': behavior.visible_state,
    },
)
