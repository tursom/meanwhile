from .declarations import StandardModule


def build(m):
    """等级、累计经验、单项练习与里程碑可独立使用，不预设升级曲线或解锁顺序。"""
    level = m.define('Level', 'core.Integer', min=1)
    xp = m.define('Experience', 'core.Integer', min=0)
    mastery = m.define('Mastery', 'std.Percentage')
    stage = m.define('MilestoneState', 'core.Enum', values=['locked', 'available', 'active', 'achieved'])
    m.component('Advancement',
                level=m.property('level', level, '等级', audience='self', unit='级'),
                xp=m.property('xp', xp, '累计经验', audience='self', unit='点'))
    # 此处只描述一项练习的进度。替换 discipline 时应同时核对 mastery，
    # 否则部分更新会保留上一项的熟练度。技能列表仍由 cognition.Skills 管理。
    m.component('Practice',
                discipline=m.property('discipline', 'core.Text', '练习项目', audience='self', importance='low'),
                mastery=m.property('mastery', mastery, '熟练度', audience='self', unit='%'))
    m.component('Milestone',
                goal=m.property('goal', 'core.Text', '里程碑', audience='self'),
                stage=m.property('stage', stage, '达成状态', audience='self'))


MODULE = StandardModule(build=build)
