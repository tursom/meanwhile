from type_system.capabilities import Capability
from .declarations import StandardModule
from .std import prop


def build(m):
    """商品挂公开标价和促销，议价者挂自己的底线。成交后另用 payments 记账。"""
    # QuoteAmount 按世界的计价单位填写，允许改价，但不是可支出的 std.Money 余额。
    amount = m.define('QuoteAmount', 'core.Integer', min=0, operations=['set'])
    pricing = m.define('Pricing', 'core.Enum', values=['fixed', 'negotiable', 'auction'])
    side = m.define('TradeSide', 'core.Enum', values=['buy', 'sell'])
    discount = m.define('Discount', 'std.Percentage', operations=['set'])
    m.component('PriceTag',
                price=m.property('price', amount, '标价', audience='observable'),
                pricing=m.property('pricing', pricing, '定价方式', audience='observable', importance='low'))
    # discount 是减去的百分比：20 表示减价 20%，不是二折，也不会改写 price。
    m.component('Promotion',
                discount=m.property('discount', discount, '减价比例', audience='observable', unit='%'))
    # buy 的 limit 是买方最高出价，sell 则是卖方最低接受价。挂商品会随持有者转移可见性。
    m.component('Bargaining',
                side=m.property('side', side, '议价方', audience='self', importance='low'),
                limit=m.property('limit', amount, '议价底线', audience='self'))


# 没有 cash 表示没有钱包；余额为 0 的实体仍有钱包。标价组件不要求持有钱包。
MODULE = StandardModule(
    build=build,
    capabilities={'economy.Wallet': Capability({'cash': ('std.Money', 0)})},
    actor_properties={'core.cash': prop('std.Money', '资金', 'self')},
)
