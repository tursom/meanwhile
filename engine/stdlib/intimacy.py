"""同意、边界、事后照护与权力交换。"""

from .declarations import StandardModule
from . import behavior


def build(m):
    consent = m.define('ConsentState', 'core.Enum',
                       values=['negotiating', 'willing', 'conditional', 'unsure', 'paused', 'withdrawn'])
    after_level = m.define('AftercareLevel', 'core.Enum', values=['none', 'light', 'standard', 'intensive'])
    after_state = m.define('AftercareState', 'core.Enum', values=['pending', 'in_progress', 'complete'])
    dynamic = m.define('PowerDynamic', 'core.Enum',
                       values=['dom_sub', 'master_slave', 'owner_pet', 'brat_tamer', 'primal', 'other'])
    protocol = m.define('ProtocolLevel', 'core.Enum', values=['light', 'standard', 'strict'])
    power_state = m.define('PowerState', 'core.Enum', values=['negotiating', 'active', 'paused', 'ended'])
    relationship_form = m.define('RelationshipForm', 'core.Enum',
                                 values=['monogamy', 'polyamory', 'open', 'swinging', 'group', 'ownership', 'other'])
    exclusivity = m.define('Exclusivity', 'core.Enum', values=['exclusive', 'limited', 'open'])
    relationship_state = m.define('RelationshipState', 'core.Enum',
                                  values=['negotiating', 'active', 'paused', 'ended'])
    risk_level = m.define('RiskLevel', 'core.Enum', values=['low', 'moderate', 'high', 'extreme'])
    risk_consent = m.define('RiskConsent', 'core.Enum', values=['pending', 'confirmed', 'revoked'])
    risk_agreement_state = m.define('RiskAgreementState', 'core.Enum',
                                    values=['draft', 'active', 'paused', 'ended'])

    consent_state = m.property('consent_state', consent, '同意状态', audience='self')
    scope = m.property('scope', 'core.Text', '同意范围/条件', audience='self')
    note = m.property('note', 'core.Text', '补充说明', audience='self', importance='low')
    m.component('Consent', state=consent_state, scope=scope, note=note)
    m.component('Boundaries',
                safeword=m.property('safeword', 'core.Text', '安全词', audience='self'),
                hard_limits=m.property('hard_limits', 'core.Text', '硬界限', audience='self'),
                soft_limits=m.property('soft_limits', 'core.Text', '软界限', audience='self', importance='low'),
                aftercare_note=m.property('aftercare_note', 'core.Text', '照护备注', audience='self',
                                          importance='low'))
    aftercare_level = m.property('aftercare_level', after_level, '照护需求', audience='self', importance='low')
    aftercare_state = m.property('aftercare_state', after_state, '照护进度', audience='self')
    notes = m.property('notes', 'core.Text', '照护内容', audience='self', importance='low')
    m.component('Aftercare', level=aftercare_level, state=aftercare_state, notes=notes)
    # 权力交换挂在关系或图边上；仅关系端点可以看到约定状态。
    dynamic_prop = m.property('dynamic', dynamic, '关系类型', audience='endpoints')
    protocol_prop = m.property('protocol', protocol, '协议强度', audience='endpoints', importance='low')
    power_state_prop = m.property('power_state', power_state, '协议状态', audience='endpoints')
    m.component('PowerExchange', dynamic=dynamic_prop, protocol=protocol_prop, state=power_state_prop)
    # 关系结构与高风险协议挂在关系或图边上；仅端点和叙述者可见。
    relationship_form_prop = m.property('relationship_form', relationship_form, '关系结构', audience='endpoints')
    exclusivity_prop = m.property('exclusivity', exclusivity, '排他程度', audience='endpoints',
                                  importance='low')
    relationship_state_prop = m.property('relationship_state', relationship_state, '关系状态',
                                         audience='endpoints')
    agreement = m.property('agreement', 'core.Text', '关系约定', audience='endpoints', importance='low')
    m.component('RelationshipStructure',
                structure=relationship_form_prop,
                exclusivity=exclusivity_prop,
                state=relationship_state_prop,
                agreement=agreement)
    risk_level_prop = m.property('risk_level', risk_level, '风险等级', audience='endpoints')
    risk_consent_prop = m.property('risk_consent', risk_consent, '明确同意状态', audience='endpoints')
    risk_scope_prop = m.property('risk_scope', 'core.Text', '协议范围', audience='endpoints')
    risk_safe_limit = m.property('risk_safe_limit', 'core.Text', '安全阈值', audience='endpoints')
    risk_stop_signal = m.property('risk_stop_signal', 'core.Text', '终止信号', audience='endpoints')
    risk_recovery_plan = m.property('risk_recovery_plan', 'core.Text', '恢复计划', audience='endpoints')
    risk_agreement_state_prop = m.property('risk_agreement_state', risk_agreement_state, '协议状态',
                                           audience='endpoints')
    m.component('RiskAgreement',
                risk_level=risk_level_prop,
                scope=risk_scope_prop,
                consent=risk_consent_prop,
                safe_limit=risk_safe_limit,
                stop_signal=risk_stop_signal,
                recovery_plan=risk_recovery_plan,
                state=risk_agreement_state_prop)
    m.component('Subspace',
                depth=m.property('depth', 'std.Percentage', '顺从空间深度', audience='self', unit='%'),
                drop_risk=m.property('drop_risk', 'std.Percentage', '事后低落风险', audience='self',
                                    unit='%', importance='low'))
    use_count = m.define('UseCount', 'core.Integer', min=0)
    m.component('PartUsage',
                uses=m.property('uses', use_count, '累计使用次数', audience='hidden', unit='次', importance='low'))


MODULE = StandardModule(
    build=build,
    actions={
        'intimacy.SetConsent': behavior.consent,
        'intimacy.SetAftercare': behavior.aftercare,
        'intimacy.RecordUse': behavior.record_use,
    },
    rewrites={
        'transforms': {
            'intimacy.SetConsentState': {
                'roles': {'actor': 'core.Character'},
                'params': {'state': 'intimacy.ConsentState'},
                'effects': [{'write': {'owner': 'actor', 'component': 'intimacy.Consent',
                                        'field': 'state', 'op': 'set', 'value': {'param': 'state'}}}],
                'record': {'type': 'intimacy.ConsentStateSet'},
            },
        },
    },
)
