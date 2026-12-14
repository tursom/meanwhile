"""基础标量和原生契约的声明助手。即使 stdlib: []，这些基础类型仍可用。

这里返回的是供 contracts.Contracts 编译的声明字典，不是回合中的实例值。
读一项声明时先看类型（合法值和运算），再看属性（含义、受众、期限），
最后看结构体（值存在哪个字段）。例如 biology.Body.satiety 的值是整数或 None，
其类型为 std.Percentage，面板标签和可见范围来自 biology.satiety。
"""


def struct(fields, *, readonly=(), properties=None, joins=None):
    """声明原生结构体；普通包组合已有属性请用 type_system.sdk.Module.struct。

    fields 把存储字段映射到类型表达式；readonly 中的字段可出现在快照，
    但不能由 changes 直接修改。properties 把局部别名映射到限定属性 ID。
    joins 可从文本映射按指定键序拼出派生属性，不增加可写字段。
    """
    return {'type': 'Struct', 'fields': fields, 'readonly': list(readonly),
            'properties': properties or {}, 'joins': joins or {}}


def prop(type_id, label, audience, importance='normal', *, lifecycle=None):
    """给值类型附加使用语义。受众由 observation.ObserverContext 检查；
    importance 影响展示取舍，不能扩大可见范围。lifecycle 描述该属性何时失效，
    不改变其他复用同一 type_id 的属性。条件过期示例见 social.py。
    """
    return {'type': type_id, 'label': label, 'audience': audience, 'importance': importance, 'lifecycle': lifecycle}


def bindings(properties):
    """同名绑定的简写：{'social.trust': ...} 生成 {'trust': 'social.trust'}。

    仅用于短名互不重复的属性集合；两个命名空间有同名属性时应显式指定别名。
    """
    result = {}
    for ref in properties:
        namespace, _, alias = ref.partition('.')
        if not namespace or not alias or '.' in alias:
            raise ValueError(f'属性需要限定名：{ref}')
        if alias in result:
            raise ValueError(f'属性短名冲突：{result[alias]} 与 {ref}，请显式指定别名')
        result[alias] = ref
    return result


def optional_fields(properties):
    """按 bindings 的短名生成可空字段，例如 social.trust 对应 trust: Optional<std.Percentage>。

    仅传入允许为空的属性。必填字段和未绑定属性的存储字段在 struct 中单独声明。
    """
    return {alias: f"Optional<{properties[ref]['type']}>" for alias, ref in bindings(properties).items()}


def enum(*values):
    """列出实际存储的枚举值。界面译名另写在 labels 中，不作为可提交的值。"""
    return {'type': 'Enum', 'values': list(values)}


def labelled_enum(**labels):
    """用同一份映射声明枚举值和显示名。例如 guarded='戒备' 存储 guarded，面板显示“戒备”。"""
    return {**enum(*labels), 'labels': labels}


def integer(**metadata):
    """整数默认只允许赋值。可用 min、max 限制范围，或用 operations 收紧权限。"""
    return {'type': 'Integer', **metadata}


def decimal(places, **metadata):
    """十进制字符串，places 是最大小数位数，unit 只用于展示。"""
    return {'type': 'Decimal', 'places': places, **metadata}


def bounded(low, high, **metadata):
    """含两端的有界整数。默认只允许直接赋值，不自动授予增减权限。"""
    return {'type': 'Bounded', 'min': low, 'max': high, **metadata}


def meter(low, high, **metadata):
    """有界整数，含两端，允许赋值和增减。阈值等元数据只描述值，不触发事件。"""
    return {**bounded(low, high), 'operations': ['set', 'increase', 'decrease'], **metadata}


def resource(capacity, *, minimum=0, operations=('set', 'increase', 'decrease')):
    """容量是实例的默认上限；增减只作用于当前值。"""
    return {'type': 'Resource', 'min': minimum, 'capacity': capacity, 'operations': list(operations)}


def reference(target):
    """target 填快照中的目标集合名，例如 items，而不是类型名或具体实例 ID。"""
    return {'type': 'Reference', 'target': target}


TYPES = {
    # 数量允许为零，延迟等必须大于零。两者默认只允许赋值，不继承 meter 的增减。
    'std.Count': integer(min=0),
    'std.Positive': integer(min=1),
    # 余额由 payments 结算；formatter 只负责显示。可改价的商品用 economy.QuoteAmount。
    'std.Money': integer(min=0, operations=[], formatter='money'),
    # 75 表示 75%，不接受 0.75。未知值由字段外层的 Optional 表达。
    'std.Percentage': meter(0, 100),
    'std.Weekday': enum('一', '二', '三', '四', '五', '六', '日'),
}
