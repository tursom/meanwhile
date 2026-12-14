from type_system.capabilities import Capability
from .declarations import StandardModule


def build(m):
    """描述观察者或设备的读数，不会授予 Local、Network 或修改 observation_sources。"""
    channel = m.define('Channel', 'core.Enum', values=['sight', 'sound', 'smell', 'taste', 'touch', 'signal'])
    quality = m.define('SignalQuality', 'core.Enum', values=['faint', 'noisy', 'clear'])
    delay = m.define('LatencyMs', 'core.Integer', min=0, operations=['set'])
    error = m.define('ErrorRate', 'std.Percentage', operations=['set'])
    m.component('Reading',
                channel=m.property('channel', channel, '采样通道', audience='self', importance='low'),
                quality=m.property('quality', quality, '信号质量', audience='self'))
    # latency 是毫秒读数，不是游戏分钟的任务延迟；写入后不会自动推迟事件。
    m.component('Telemetry',
                latency=m.property('latency', delay, '报告延迟', audience='self', unit='ms', importance='low'))
    # 误报与漏报的统计基数不同，二者不必相加等于 100。hidden 不在玩家面板展示。
    m.component('Calibration',
                false_alarm=m.property('false_alarm', error, '误报率', audience='hidden', unit='%'),
                miss=m.property('miss', error, '漏报率', audience='hidden', unit='%'))


# Local 使用自身位置；Network 只借用直接授权来源的现场，不继承私有属性或转授权。
# 因此城市网络可以没有自身位置。普通回合不能通过写 observation_sources 给自己授权。
MODULE = StandardModule(build=build, readonly=('observation_sources',), capabilities={
    'perception.Local': Capability({}, ('spatial.Located',)),
    'perception.Network': Capability({'observation_sources': ('List<core.CharacterRef>', [])}),
})
