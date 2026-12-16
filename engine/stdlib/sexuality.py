from .declarations import StandardModule
from . import behavior


def build(m):
    """私密的性反应与身体状态。数据不自动结算。"""
    phase = m.define('SexualPhase', 'core.Enum', values=['calm', 'aroused', 'edging', 'climax', 'afterglow'])
    erection = m.define('ErectionState', 'core.Enum', values=['flaccid', 'partial', 'erect', 'throbbing'])
    lubrication = m.define('Lubrication', 'core.Enum', values=['dry', 'damp', 'wet', 'slick'])
    tightness = m.define('Tightness', 'core.Enum', values=['tense', 'relaxed', 'supple', 'open'])
    insertion = m.define('InsertionState', 'core.Enum', values=['partial', 'inserted', 'retained'])
    urethral_opening = m.define('UrethralOpening', 'core.Enum', values=['closed', 'slightly_open', 'stretched'])
    orgasms = m.define('ClimaxCount', 'core.Integer', min=0)
    millimetres = m.define('Millimetres', 'core.Integer', min=0)
    grams = m.define('MassGrams', 'core.Integer', min=0)
    arousal = m.property('arousal', 'std.Percentage', '性唤起', audience='self', unit='%')
    pleasure = m.property('pleasure', 'std.Percentage', '快感', audience='self', unit='%')
    overstimulation = m.property('overstimulation', 'std.Percentage', '过度刺激', audience='self',
                                 unit='%', importance='low')
    count = m.property('orgasms', orgasms, '高潮次数', audience='self', unit='次', importance='low')
    sensitivity = m.property('sensitivity', 'std.Percentage', '敏感度', audience='self', unit='%', importance='low')
    engorgement = m.property('engorgement', 'std.Percentage', '充血程度', audience='self', unit='%', importance='low')
    current_diameter = m.property('current_diameter', millimetres, '当前口径', audience='self', unit='mm')
    trained_capacity = m.property('trained_capacity', millimetres, '已训练上限', audience='self', unit='mm',
                                  importance='low')
    elasticity = m.property('elasticity', 'std.Percentage', '弹性', audience='self', unit='%', importance='low')
    strain = m.property('strain', 'std.Percentage', '张力/疲劳', audience='self', unit='%', importance='low')
    object_ref = m.property('object', 'core.ItemRef', '插入物', audience='self')
    depth = m.property('depth', millimetres, '深度', audience='self', unit='mm', importance='low')
    girth = m.property('girth', millimetres, '围度', audience='self', unit='mm', importance='low')
    gape_state = m.property('gape_state', insertion, '容纳状态', audience='self', importance='low')
    opening = m.property('urethral_opening', urethral_opening, '尿道口状态', audience='self', importance='low')
    scrotum_length = m.property('scrotum_length', millimetres, '下垂长度', audience='self', unit='mm')
    tension = m.property('tension', 'std.Percentage', '牵拉张力', audience='self', unit='%')
    load = m.property('load', grams, '当前负重', audience='self', unit='g')
    fatigue = m.property('fatigue', 'std.Percentage', '疲劳', audience='self', unit='%', importance='low')
    soreness = m.property('soreness', 'std.Percentage', '酸痛', audience='self', unit='%', importance='low')
    cooldown = m.property('cooldown', 'std.Count', '冷却分钟', audience='self', unit='分钟', importance='low')
    flush = m.property('flush', 'std.Percentage', '潮红', audience='self', unit='%', importance='low')
    sweat = m.property('sweat', 'std.Percentage', '出汗', audience='self', unit='%', importance='low')
    trembling = m.property('trembling', 'std.Percentage', '颤抖', audience='self', unit='%', importance='low')
    vocalization = m.property('vocalization', 'std.Percentage', '发声程度', audience='self', unit='%',
                              importance='low')
    # 所有字段都是 self：叙述者可在完整资料中核对，观察者面板只对本人展示。
    # 可见的脸红、喘息或姿态仍写 pose/expression，不用这些组件代替现场描写。
    m.component('Arousal',
                arousal=arousal,
                pleasure=pleasure,
                overstimulation=overstimulation)
    m.component('Climax',
                phase=m.property('phase', phase, '性反应阶段', audience='self'),
                orgasms=count)
    m.component('Erection',
                state=m.property('state', erection, '勃起状态', audience='self'),
                sensitivity=sensitivity)
    m.component('Vulva',
                lubrication=m.property('lubrication', lubrication, '润滑程度', audience='self'),
                engorgement=engorgement,
                sensitivity=sensitivity)
    m.component('Anus',
                tightness=m.property('tightness', tightness, '松紧状态', audience='self'),
                sensitivity=sensitivity)
    m.component('Chest',
                engorgement=engorgement,
                sensitivity=sensitivity)
    m.component('ArousalSigns',
                flush=flush,
                sweat=sweat,
                trembling=trembling,
                vocalization=vocalization)
    # 扩张程度记录当前口径、长期训练上限和张力；是否允许插入由变换或故事规则判断。
    m.component('Dilation',
                current=current_diameter,
                trained=trained_capacity,
                elasticity=elasticity,
                strain=strain)
    m.component('Insertion',
                object=object_ref,
                depth=depth,
                girth=girth,
                state=gape_state)
    m.component('Penis',
                girth=girth,
                engorgement=engorgement,
                urethral_opening=opening)
    m.component('Scrotum',
                length=scrotum_length,
                tension=tension,
                strain=strain,
                load=load)
    m.component('Recovery',
                fatigue=fatigue,
                soreness=soreness,
                cooldown=cooldown)
    m.component('Clitoris',
                engorgement=engorgement,
                sensitivity=sensitivity)
    m.component('Mouth',
                lubrication=m.property('mouth_lubrication', lubrication, '口腔湿润度', audience='self'),
                sensitivity=sensitivity)
    m.component('Stimulation',
                intensity=m.property('stimulation_intensity', 'std.Percentage', '局部刺激强度',
                                    audience='self', unit='%'))

MODULE = StandardModule(
    build=build,
    actions={
        'sexuality.Stimulate': behavior.stimulate,
        'sexuality.RecordClimax': behavior.climax,
        'sexuality.Recover': behavior.recover,
        'sexuality.Insert': behavior.insert,
        'sexuality.Withdraw': behavior.withdraw,
        'sexuality.Stretch': behavior.stretch,
        'sexuality.SetStimulation': behavior.set_stimulation,
    },
    rewrites={
        'transforms': {
            'sexuality.Arouse': {
                'roles': {'subject': 'core.Character'},
                'params': {'amount': 'std.Positive'},
                'effects': [
                    {'write': {'owner': 'subject', 'component': 'sexuality.Arousal',
                               'field': 'arousal', 'op': 'increase', 'value': {'param': 'amount'}}},
                    {'write': {'owner': 'subject', 'component': 'sexuality.Arousal',
                               'field': 'pleasure', 'op': 'increase', 'value': {'param': 'amount'}}},
                ],
                'record': {'type': 'sexuality.Aroused'},
            },
        },
    },
)
