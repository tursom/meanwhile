"""可选身体配置模型：身份与部位分开、未知与明确缺失分开，允许幻想部位按语义组合。"""

from .declarations import StandardModule


def build(m):
    configuration = m.define('BodyConfiguration', 'core.Enum',
                             values=['unspecified', 'template', 'custom'])
    presence = m.define('PartPresence', 'core.Enum',
                        values=['present', 'absent', 'unknown', 'prosthetic', 'fantasy'])

    # 角色级配置摘要：整体模板、身体改造与说明，不要求填写身份认同。
    profile = m.component(
        'Profile',
        template=m.property('profile_template', 'core.Text', '身体模板', audience='self'),
        configuration=m.property('configuration', configuration, '配置来源', audience='self'),
        summary=m.property('summary', 'core.Text', '身体配置摘要', audience='self'),
        modifications=m.property('modifications', 'core.Text', '改造/假体/医疗自述', audience='self'),
        notes=m.property('profile_notes', 'core.Text', '备注', audience='self', importance='low'),
    )

    # 实际存在的部位节点。部位语义用通用角色标记，不把人类器官枚举写死。
    part_kind = m.property('part_kind', 'core.Text', '部位种类', audience='observable')
    part_label = m.property('part_label', 'core.Text', '部位名称', audience='observable', importance='low')
    part_presence = m.property('part_presence', presence, '存在形式', audience='observable')
    penetrative = m.property('penetrative', 'core.Boolean', '可进入/穿透', audience='observable', importance='low')
    receptive = m.property('receptive', 'core.Boolean', '可容纳/接受', audience='observable', importance='low')
    lubricating = m.property('lubricating', 'core.Boolean', '可润滑', audience='observable', importance='low')
    gestational = m.property('gestational', 'core.Boolean', '可承载妊娠', audience='observable', importance='low')
    erogenous = m.property('erogenous', 'core.Boolean', '性敏感', audience='observable', importance='low')
    part_note = m.property('part_note', 'core.Text', '部位备注', audience='self', importance='low')
    m.node('Part', role='part',
           kind=part_kind,
           label=part_label,
           presence=part_presence,
           penetrative=penetrative,
           receptive=receptive,
           lubricating=lubricating,
           gestational=gestational,
           erogenous=erogenous,
           note=part_note)

    # 明确缺失、未确定或只作声明的条目；挂在人物下，不产生实际部位节点。
    declared_kind = m.property('declared_kind', 'core.Text', '声明部位种类', audience='hidden')
    declared_label = m.property('declared_label', 'core.Text', '声明部位名称', audience='hidden',
                                importance='low')
    declared_presence = m.property('declared_presence', presence, '声明存在状态', audience='hidden')
    declared_note = m.property('declared_note', 'core.Text', '声明备注', audience='hidden', importance='low')
    m.node('PartStatus',
           kind=declared_kind,
           label=declared_label,
           presence=declared_presence,
           note=declared_note)
    m.edge('Declares', 'core.Character', 'body.PartStatus', unique=False)


MODULE = StandardModule(build=build)
