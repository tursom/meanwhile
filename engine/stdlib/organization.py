from .declarations import StandardModule


def build(m):
    """Badge 挂佩戴者，Membership 挂成员与组织间的关系或图边，Staffing 挂组织本身。"""
    status = m.define('MemberStatus', 'core.Enum', values=['candidate', 'active', 'suspended', 'former'])
    tenure = m.define('TenureDays', 'core.Integer', min=0)
    size = m.define('Headcount', 'core.Integer', min=0)
    m.component('Badge',
                unit=m.property('unit', 'core.Text', '挂牌部门', audience='observable', importance='low'),
                title=m.property('title', 'core.Text', '挂牌职衔', audience='observable'))
    # 挂牌信息和实际资格分开：旁人能看到职衔，只有关系两端能查看成员状态和在籍天数。
    # tenure 不随日期自动增长，修改 status 也不会自动重算组织人数。
    m.component('Membership',
                status=m.property('status', status, '成员状态', audience='endpoints'),
                tenure=m.property('tenure', tenure, '在籍天数', audience='endpoints', unit='天', importance='low'))
    m.component('Staffing',
                headcount=m.property('headcount', size, '实际人数', audience='hidden', unit='人'))


MODULE = StandardModule(build=build)
